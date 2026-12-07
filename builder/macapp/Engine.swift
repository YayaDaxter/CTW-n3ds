import AppKit
import Foundation

// The engine is the builder's Python package inside the app (Contents/Resources/engine, ctwbuild/api.py):
//     python3 -I -B -u engine/ctw.py api
// one JSON request on stdin, JSON Lines on stdout ({"t": "log" | "progress" | "result" | "error", ...}).
// -I: no user site-packages / PYTHON* variables; -B: no __pycache__ inside the signed bundle (codesign --verify
// would fail after the first run); -u: every line arrives at once.  The window, --selftest and --headless all go
// through EngineJob, so the headless checks run the window's own code path.

enum PythonLookup {
    case found(URL)
    case needsCommandLineTools      // Apple's /usr/bin/python3 is only a stub until the Command Line Tools are in
    case none
}

enum Engine {
    static var resources: URL {
        Bundle.main.resourceURL ?? URL(fileURLWithPath: CommandLine.arguments[0]).deletingLastPathComponent()
    }
    static var script: URL { resources.appendingPathComponent("engine/ctw.py") }

    static var tag: String {
        (Bundle.main.object(forInfoDictionaryKey: "CTWBuilderTag") as? String) ?? "dev"
    }

    /// run a program, wait, return (exit code, stdout)
    @discardableResult
    static func runQuiet(_ path: String, _ args: [String]) -> (Int32, String) {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: path)
        p.arguments = args
        let pipe = Pipe()
        p.standardOutput = pipe
        p.standardError = FileHandle.nullDevice
        p.standardInput = FileHandle.nullDevice
        do { try p.run() } catch { return (-1, "") }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        p.waitUntilExit()
        return (p.terminationStatus, String(data: data, encoding: .utf8) ?? "")
    }

    static func pythonUsable(_ url: URL) -> Bool {
        guard FileManager.default.isExecutableFile(atPath: url.path) else { return false }
        return runQuiet(url.path, ["-I", "-c", "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)"]).0 == 0
    }

    /// python3 >= 3.9: a bundled one (none yet), Apple's (only when the Command Line Tools are installed: running
    /// the /usr/bin/python3 stub otherwise pops up Apple's install dialog), then Homebrew / python.org
    static func findPython() -> PythonLookup {
        let bundled = resources.appendingPathComponent("python/bin/python3")
        if pythonUsable(bundled) { return .found(bundled) }
        var clt = false
        let (rc, dir) = runQuiet("/usr/bin/xcode-select", ["-p"])
        if rc == 0 {
            let d = dir.trimmingCharacters(in: .whitespacesAndNewlines)
            clt = !d.isEmpty && FileManager.default.isExecutableFile(atPath: d + "/usr/bin/python3")
        }
        if clt, pythonUsable(URL(fileURLWithPath: "/usr/bin/python3")) {
            return .found(URL(fileURLWithPath: "/usr/bin/python3"))
        }
        for p in ["/opt/homebrew/bin/python3", "/usr/local/bin/python3",
                  "/Library/Frameworks/Python.framework/Versions/Current/bin/python3"] {
            if pythonUsable(URL(fileURLWithPath: p)) { return .found(URL(fileURLWithPath: p)) }
        }
        return clt ? .none : .needsCommandLineTools
    }
}

/// one `ctw.py api` request.  Events arrive on `queue` in order, then onExit(exit code) once.
final class EngineJob {
    let process = Process()
    private let input = Pipe()
    private let output = Pipe()
    private let errors = Pipe()
    private let lock = NSLock()
    private var outBuffer = Data()
    private var errBuffer = Data()
    private var openStreams = 2
    private let queue: DispatchQueue
    private let onEvent: ([String: Any]) -> Void
    private let onExit: (Int32) -> Void
    private var keepAlive: EngineJob?                     // the job lives until its process has exited

    init(python: URL, request: [String: Any], queue: DispatchQueue = .main,
         onEvent: @escaping ([String: Any]) -> Void, onExit: @escaping (Int32) -> Void) throws {
        self.queue = queue
        self.onEvent = onEvent
        self.onExit = onExit
        process.executableURL = python
        process.arguments = ["-I", "-B", "-u", Engine.script.path, "api"]
        process.currentDirectoryURL = Engine.script.deletingLastPathComponent()
        process.standardInput = input
        process.standardOutput = output
        process.standardError = errors
        output.fileHandleForReading.readabilityHandler = { [weak self] h in self?.consume(h.availableData, stderr: false) }
        errors.fileHandleForReading.readabilityHandler = { [weak self] h in self?.consume(h.availableData, stderr: true) }
        try process.run()
        keepAlive = self
        var line = try JSONSerialization.data(withJSONObject: request, options: [])
        line.append(0x0A)
        try input.fileHandleForWriting.write(contentsOf: line)
        // stdin stays open: with "lifeline" the engine stops when it closes (the app quit or crashed)
    }

    private func consume(_ data: Data, stderr: Bool) {
        lock.lock()
        if data.isEmpty {                                  // end of this stream
            (stderr ? errors : output).fileHandleForReading.readabilityHandler = nil
            let rest = stderr ? errBuffer : outBuffer
            if !rest.isEmpty { deliver(rest, stderr: stderr) }
            if stderr { errBuffer.removeAll() } else { outBuffer.removeAll() }
            openStreams -= 1
            let last = openStreams == 0
            lock.unlock()
            if last {
                // both streams are closed: the process is ending; its exit code comes after every event
                DispatchQueue.global().async { [self] in
                    process.waitUntilExit()
                    try? input.fileHandleForWriting.close()
                    let status = process.terminationStatus
                    queue.async {
                        self.onExit(status)
                        self.keepAlive = nil
                    }
                }
            }
            return
        }
        if stderr { errBuffer.append(data) } else { outBuffer.append(data) }
        while true {
            let buf = stderr ? errBuffer : outBuffer
            guard let nl = buf.firstIndex(of: 0x0A) else { break }
            let line = buf.subdata(in: buf.startIndex..<nl)
            if stderr { errBuffer.removeSubrange(errBuffer.startIndex...nl) } else { outBuffer.removeSubrange(outBuffer.startIndex...nl) }
            deliver(line, stderr: stderr)
        }
        lock.unlock()
    }

    private func deliver(_ line: Data, stderr: Bool) {
        var event: [String: Any]
        if !stderr, let obj = (try? JSONSerialization.jsonObject(with: line)) as? [String: Any] {
            event = obj
        } else {
            event = ["t": "stderr", "text": String(decoding: line, as: UTF8.self)]
        }
        let handler = onEvent
        queue.async { handler(event) }
    }

    /// ask the build to stop: it ends at its next step, ffmpeg / dspenc at once, then cleans up (api.py)
    func cancel() {
        try? input.fileHandleForWriting.write(contentsOf: Data("cancel\n".utf8))
    }

    /// SIGTERM: the engine treats it as cancel too
    func terminate() {
        if process.isRunning { process.terminate() }
    }

    var isRunning: Bool { process.isRunning }
}

/// --selftest and --headless: no window, the same EngineJob as the window
enum Headless {
    /// one request, waited for; every event goes to `each` (on a private queue) and is collected
    static func request(_ python: URL, _ req: [String: Any], each: (([String: Any]) -> Void)? = nil)
        -> (events: [[String: Any]], status: Int32) {
        let q = DispatchQueue(label: "ctw.headless")
        let done = DispatchSemaphore(value: 0)
        var events: [[String: Any]] = []
        var status: Int32 = -1
        do {
            let job = try EngineJob(python: python, request: req, queue: q, onEvent: { ev in
                events.append(ev)
                each?(ev)
            }, onExit: { s in
                status = s
                done.signal()
            })
            done.wait()
            _ = job
        } catch {
            return ([["t": "error", "text": "cannot start python: \(error)"]], -1)
        }
        return q.sync { (events, status) }
    }

    static func result(_ events: [[String: Any]]) -> [String: Any]? {
        events.last(where: { $0["t"] as? String == "result" })?["data"] as? [String: Any]
    }

    static func python() -> URL? {
        switch Engine.findPython() {
        case .found(let u): return u
        case .needsCommandLineTools: print("FAILED: no python3: the Command Line Tools are not installed"); return nil
        case .none: print("FAILED: no python3 >= 3.9 found"); return nil
        }
    }

    /// checks the app without a window: python, the engine (env), the station list, a wrong .nds refused
    static func selftest() -> Int32 {
        var bad: [String] = []
        guard let py = python() else { return 1 }
        if !FileManager.default.fileExists(atPath: Engine.script.path) { print("FAILED: \(Engine.script.path) missing"); return 1 }
        let env = request(py, ["cmd": "env"])
        guard env.status == 0, let e = result(env.events) else {
            print("FAILED: env: \(env.events)")
            return 1
        }
        let tools = e["tools"] as? [String: Bool] ?? [:]
        for t in ["makerom", "bannertool"] where tools[t] != true { bad.append("tool \(t) missing") }
        let embedded = e["embedded_stations"] as? [Int] ?? []
        if !embedded.isEmpty {
            for t in ["ffmpeg", "dspenc"] where tools[t] != true { bad.append("tool \(t) missing (stations embedded)") }
        }
        let d = request(py, ["cmd": "describe"])
        let stations = (result(d.events)?["stations"] as? [[String: Any]]) ?? []
        if d.status != 0 || stations.count < 17 { bad.append("describe: \(stations.count) stations, exit \(d.status)") }
        let avail = stations.filter { ($0["available"] as? Bool) == true && ($0["embedded"] as? Bool) == true }
            .compactMap { $0["slot"] as? Int }
        if avail.sorted() != embedded.sorted() { bad.append("embedded \(embedded) but describe offers \(avail)") }
        if result(d.events)?["estimate"] == nil { bad.append("describe without estimate") }
        let wrong = Bundle.main.bundleURL.appendingPathComponent("Contents/Info.plist").path
        let w = request(py, ["cmd": "describe", "nds": wrong])
        let rom = result(w.events)?["rom"] as? [String: Any]
        if rom == nil || (rom?["ok"] as? Bool) != false { bad.append("a wrong .nds was not refused") }
        if !FileManager.default.fileExists(atPath: Engine.resources.appendingPathComponent("AppIcon.icns").path) {
            bad.append("no AppIcon.icns")
        }
        for b in bad { print("FAILED: \(b)") }
        if bad.isEmpty {
            print("selftest ok: python \(e["python"] ?? "?") (\(py.path)), tag \(e["tag"] ?? "?"), tools \(tools.filter { $0.value }.keys.sorted()), "
                  + "rosetta needed \(flag(e["rosetta_needed"])) ok \(flag(e["rosetta_ok"])), embedded stations \(embedded), "
                  + "describe \(stations.count) stations, wrong .nds refused")
        }
        return bad.isEmpty ? 0 : 1
    }

    /// a build from a JSON request file ({"nds", "iso", "out", "stations", "test", ...}) through the window's
    /// engine path; prints the log, exits 0 when the .cia is made
    static func build(requestFile: String) -> Int32 {
        guard let py = python() else { return 1 }
        guard let data = FileManager.default.contents(atPath: requestFile),
              var req = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else {
            print("FAILED: cannot read \(requestFile)")
            return 1
        }
        req["cmd"] = "build"
        req["lifeline"] = true
        let r = request(py, req) { ev in
            switch ev["t"] as? String {
            case "log", "stderr": print(ev["text"] as? String ?? "")
            case "progress": print(String(format: "[%3.0f %%] ", ((ev["frac"] as? Double) ?? 0) * 100) + (ev["text"] as? String ?? ""))
            case "error": print("ERROR: \(ev["text"] as? String ?? "")")
            case "result":
                if let d = ev["data"] as? [String: Any],
                   let json = try? JSONSerialization.data(withJSONObject: d, options: [.sortedKeys]) {
                    print("RESULT: " + String(decoding: json, as: UTF8.self))
                }
            default: break
            }
            fflush(stdout)
        }
        return r.status
    }
}
