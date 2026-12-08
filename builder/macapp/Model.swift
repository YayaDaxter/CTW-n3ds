import AppKit
import Foundation

// The window's state.  Every input change asks the engine `describe` again (debounced, older answers dropped by
// sequence number, like page.html's describeSeq): file checks, the station list and the disk-space estimate
// all come from Python (ctwbuild/build.py describe / estimate), so the window and `ctw.py build` never disagree.

struct Check {
    let ok: Bool
    let text: String
}

struct Station: Identifiable {
    let slot: Int
    let name: String
    let genre: String
    let source: String          // "psp" | "mod"
    let available: Bool
    let embedded: Bool
    let isDefault: Bool
    let bytes: Int64
    let seconds: Double
    var id: Int { slot }
}

struct Estimate {
    let peak: Int64
    let final: Int64
    let free: Int64
    let cia: Int64
    let audio: Int64
    let name: String?           // the file name a build would get now (an earlier result is never overwritten)
    let ok: Bool
    let fat32ok: Bool
}

struct BuildResult {
    let cia: String
    let name: String
    let txt: String?
    let bytes: Int64
    let notes: [String]
    let notesAll: [String: [String]]                 // per language (notes_all); an older engine sends none
    let stations: [String]
    var notesNow: [String] { notesAll[L.lang] ?? notes }
}

enum Phase {
    case idle, running, cancelling, done, failed, cancelled
}

func num(_ v: Any?) -> Int64 { (v as? NSNumber)?.int64Value ?? 0 }
func flag(_ v: Any?) -> Bool { (v as? NSNumber)?.boolValue ?? false }

/// the window's language (Strings.swift), whatever the Mac's number format: ru "1,4 GB"-style comma, en a point
func sizeText(_ n: Int64) -> String {
    let mb = Double(n) / 1_048_576
    if mb >= 1000 {
        return String(format: "%.1f ", mb / 1024).replacingOccurrences(of: ".", with: L.t("unit.point")) + L.t("unit.gb")
    }
    return String(format: "%.0f ", max(mb, n > 0 ? 1 : 0)) + L.t("unit.mb")
}

func minutesText(_ s: Double) -> String {
    let m = Int((s / 60).rounded())
    return m >= 60 ? "\(m / 60) \(L.t("unit.h")) \(m % 60) \(L.t("unit.min"))" : "\(m) \(L.t("unit.min"))"
}

final class BuildModel: ObservableObject {
    static let shared = BuildModel()

    // inputs (kept between launches)
    @Published var nds = "" { didSet { changed() } }
    @Published var iso = "" { didSet { changed() } }
    @Published var mod = "" { didSet { changed() } }
    @Published var dsp = "" { didSet { changed() } }
    @Published var out = "" { didSet { changed() } }
    @Published var test = false { didSet { changed() } }
    @Published var starterSave = false { didSet { changed() } }   // romfs:/ctw.sav = the builder's 100 % save
    @Published var picked: Set<Int> = [] { didSet { changed() } }
    @Published var customStations = false { didSet { changed() } }

    // environment
    @Published var python: PythonLookup = .none
    @Published var pythonChecked = false
    @Published var rosettaNeeded = false
    @Published var rosettaOK = true
    @Published var embedded: [Int] = []
    @Published var envLoaded = false              // the engine has answered `env`: embedded / encryptedOK are known
    @Published var encryptedOK = true             // rom_delta.bin is in the app: an encrypted dump is taken too
    @Published var musicTools = true
    @Published var missingMusicTools: [String] = []
    @Published var engineError: String?

    // what the inputs are (describe)
    @Published var romCheck: Check?
    @Published var isoCheck: Check?
    @Published var modCheck: Check?
    @Published var dspCheck: Check?
    @Published var starterSaveAvailable = false   // describe: the save file is in the engine's data folder and valid
    @Published var stations: [Station] = []
    @Published var estimate: Estimate?
    @Published var describing = false
    @Published var slowDescribe = false     // > 3 s: most likely macOS is asking for folder access (TCC)

    // the build
    @Published var phase: Phase = .idle
    @Published var progress = 0.0
    @Published var phaseText = ""
    @Published var log: [String] = []
    @Published var result: BuildResult?
    @Published var errorText: String?
    @Published var rosettaInstalling = false

    private var loading = true
    private var describeWork: DispatchWorkItem?
    private var describeSeq = 0
    private var describeJob: EngineJob?
    private var buildJob: EngineJob?
    private var envJob: EngineJob?
    private var afterBuild: [() -> Void] = []
    // the window's own (not the engine's) texts kept in the state: said again after a language switch
    private var phaseKey: String?
    private var errorMake: (() -> String)?
    private var engineErrorMake: (() -> String)?
    private var errorTexts: [String: String] = [:]   // a build error in both languages (the engine's "texts")
    private let defaults = UserDefaults.standard

    init() {
        nds = defaults.string(forKey: "nds") ?? ""
        iso = defaults.string(forKey: "iso") ?? ""
        mod = defaults.string(forKey: "mod") ?? ""
        dsp = defaults.string(forKey: "dsp") ?? ""
        out = defaults.string(forKey: "out")
            ?? (FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Desktop/CTW-port").path)
        test = defaults.bool(forKey: "test")
        starterSave = defaults.bool(forKey: "starterSave")
        customStations = defaults.bool(forKey: "customStations")
        picked = Set((defaults.array(forKey: "picked") as? [Int]) ?? [])
        loading = false
    }

    var isBuilding: Bool { phase == .running || phase == .cancelling }

    var pythonURL: URL? {
        if case .found(let u) = python { return u }
        return nil
    }

    private func changed() {
        if loading { return }
        defaults.set(nds, forKey: "nds")
        defaults.set(iso, forKey: "iso")
        defaults.set(mod, forKey: "mod")
        defaults.set(dsp, forKey: "dsp")
        defaults.set(out, forKey: "out")
        defaults.set(test, forKey: "test")
        defaults.set(starterSave, forKey: "starterSave")
        defaults.set(customStations, forKey: "customStations")
        defaults.set(Array(picked).sorted(), forKey: "picked")
        scheduleDescribe()
    }

    private func say(_ key: String) {
        phaseKey = key
        phaseText = L.t(key)
    }

    /// the RU | EN switch: the window's kept texts again, then the engine's (checks, estimate) through describe.
    /// A build's error and result notes came in both languages and follow the switch; its log stays as made
    func languageChanged() {
        if let k = phaseKey { phaseText = L.t(k) }
        if let e = errorMake { errorText = e() }
        if phase == .failed, let t = errorTexts[L.lang] { errorText = t }
        if let e = engineErrorMake { engineError = e() }
        describe()
    }

    // ------------------------------------------------------------ start: python, env

    func start() {
        pythonChecked = false
        DispatchQueue.global().async {
            let p = Engine.findPython()
            DispatchQueue.main.async {
                self.python = p
                self.pythonChecked = true
                if let u = self.pythonURL { self.loadEnv(u) }
                if case .needsCommandLineTools = p { self.askForCommandLineTools() }
            }
        }
    }

    private func loadEnv(_ py: URL) {
        var data: [String: Any]?
        var err: String?
        do {
            envJob = try EngineJob(python: py, request: ["cmd": "env", "lang": L.lang], onEvent: { ev in
                if ev["t"] as? String == "result" { data = ev["data"] as? [String: Any] }
                if ev["t"] as? String == "error" { err = ev["text"] as? String }
            }, onExit: { _ in
                guard let d = data else {
                    self.engineErrorMake = { L.t("err.engine", err ?? "") }
                    self.engineError = L.t("err.engine", err ?? "")
                    return
                }
                self.engineErrorMake = nil
                self.engineError = nil
                self.rosettaNeeded = flag(d["rosetta_needed"])
                self.rosettaOK = flag(d["rosetta_ok"])
                self.embedded = (d["embedded_stations"] as? [Int]) ?? []
                self.encryptedOK = flag(d["encrypted_ok"])
                let tools = d["tools"] as? [String: Any] ?? [:]
                self.missingMusicTools = ["ffmpeg", "dspenc"].filter { !flag(tools[$0]) }
                self.musicTools = self.missingMusicTools.isEmpty
                self.envLoaded = true
                self.describe()
            })
        } catch {
            let why = error.localizedDescription
            engineErrorMake = { L.t("err.python", why) }
            engineError = L.t("err.python", why)
        }
    }

    func askForCommandLineTools() {
        let a = NSAlert()
        a.alertStyle = .warning
        a.messageText = L.t("clt.title")
        a.informativeText = L.t("clt.text")
        a.addButton(withTitle: L.t("clt.install"))
        a.addButton(withTitle: L.t("clt.later"))
        if a.runModal() == .alertFirstButtonReturn {
            Engine.runQuiet("/usr/bin/xcode-select", ["--install"])
        }
    }

    /// Rosetta (Apple's) runs the x86_64 ffmpeg; only on the user's click
    func installRosetta() {
        rosettaInstalling = true
        log.append(L.t("rosetta.log.start"))
        DispatchQueue.global().async {
            let (rc, text) = Engine.runQuiet("/usr/sbin/softwareupdate", ["--install-rosetta", "--agree-to-license"])
            let ok = rc == 0 && Engine.runQuiet("/usr/bin/arch", ["-x86_64", "/usr/bin/true"]).0 == 0
            DispatchQueue.main.async {
                self.rosettaInstalling = false
                self.rosettaOK = ok
                if !text.isEmpty { self.log.append(text) }
                self.log.append(L.t(ok ? "rosetta.log.ok" : "rosetta.log.fail"))
            }
        }
    }

    // ------------------------------------------------------------ describe

    private func request(_ cmd: String) -> [String: Any] {
        // the starter save only while the engine has the file: a kept "on" from an app that had it must not make
        // every build fail in one that has not (the checkbox is hidden then)
        var r: [String: Any] = ["cmd": cmd, "lang": L.lang, "test": test, "starter_save": starterSave && starterSaveAvailable]
        for (k, v) in [("nds", nds), ("iso", iso), ("mod", mod), ("dsp", dsp), ("out", out)] where !v.isEmpty {
            r[k] = (v as NSString).expandingTildeInPath
        }
        if customStations {
            r["stations"] = Array(picked).sorted()
        }
        return r
    }

    func scheduleDescribe() {
        describeWork?.cancel()
        let w = DispatchWorkItem { [weak self] in self?.describe() }
        describeWork = w
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.4, execute: w)
    }

    func describe() {
        guard let py = pythonURL else { return }
        describeSeq += 1
        let seq = describeSeq
        describeJob?.terminate()
        describing = true
        // a file in Downloads / Documents / Desktop: python (our child) waits in open() until the user answers
        // macOS's "allow CTW Builder to access ..." prompt; say so instead of a silent "loading"
        DispatchQueue.main.asyncAfter(deadline: .now() + 3) { [weak self] in
            if let self = self, seq == self.describeSeq, self.describing { self.slowDescribe = true }
        }
        var data: [String: Any]?
        describeJob = try? EngineJob(python: py, request: request("describe"), onEvent: { ev in
            if ev["t"] as? String == "result" { data = ev["data"] as? [String: Any] }
        }, onExit: { [weak self] _ in
            guard let self = self, seq == self.describeSeq else { return }
            self.describing = false
            self.slowDescribe = false
            if let d = data { self.apply(d) }
        })
    }

    private func check(_ v: Any?) -> Check? {
        guard let d = v as? [String: Any] else { return nil }
        return Check(ok: flag(d["ok"]), text: d["text"] as? String ?? "")
    }

    private func apply(_ d: [String: Any]) {
        romCheck = check(d["rom"])
        isoCheck = check(d["iso"])
        modCheck = check(d["mod"])
        dspCheck = check(d["dsp"])
        let hadSave = starterSaveAvailable
        starterSaveAvailable = flag(d["starter_save_available"])
        // the first answer that says the save is there: ask again, so the name preview shows "-save" for a kept "on"
        if starterSaveAvailable && !hadSave && starterSave { scheduleDescribe() }
        stations = ((d["stations"] as? [[String: Any]]) ?? []).map { s in
            Station(slot: Int(num(s["slot"])), name: s["name"] as? String ?? "", genre: s["genre"] as? String ?? "",
                    source: s["source"] as? String ?? "", available: flag(s["available"]),
                    embedded: flag(s["embedded"]), isDefault: flag(s["default"]), bytes: num(s["bytes"]),
                    seconds: (s["seconds"] as? NSNumber)?.doubleValue ?? 0)
        }
        if let e = d["estimate"] as? [String: Any] {
            estimate = Estimate(peak: num(e["peak_bytes"]), final: num(e["final_bytes"]), free: num(e["free_bytes"]),
                                cia: num(e["cia_bytes"]), audio: num(e["audio_bytes"]),
                                name: e["name"] as? String, ok: flag(e["ok"]), fat32ok: flag(e["fat32_ok"]))
        }
    }

    // ------------------------------------------------------------ stations

    func isOn(_ s: Station) -> Bool {
        customStations ? picked.contains(s.slot) : (s.isDefault && s.available)
    }

    func set(_ s: Station, _ on: Bool) {
        var p = customStations ? picked : Set(stations.filter { $0.isDefault && $0.available }.map { $0.slot })
        if on { p.insert(s.slot) } else { p.remove(s.slot) }
        loading = true                                    // one describe for both changes
        picked = p
        loading = false
        customStations = true
    }

    func pickDefault() { customStations = false }

    func pickAll() {
        loading = true
        picked = Set(stations.map { $0.slot })
        loading = false
        customStations = true
    }

    func pickNone() {
        loading = true
        picked = []
        loading = false
        customStations = true
    }

    var chosen: [Station] { stations.filter { $0.available && isOn($0) } }

    /// the app without embedded stations: the mod folder is asked for in the radio section itself
    var modRowInStations: Bool { envLoaded && embedded.isEmpty }

    /// no ffmpeg / dspenc in the app, yet the inputs ask for converted music (the PSP image or a station): the
    /// build would only fail later (build.py), so the window says it and keeps the button off
    var musicBlocked: Bool { envLoaded && !musicTools && (!iso.isEmpty || !chosen.isEmpty) }

    // ------------------------------------------------------------ the build

    var canBuild: Bool {
        guard pythonURL != nil, !isBuilding, romCheck?.ok == true, !out.isEmpty else { return false }
        if !iso.isEmpty && isoCheck?.ok != true { return false }
        if !mod.isEmpty && modCheck?.ok != true { return false }
        if !dsp.isEmpty && dspCheck?.ok != true { return false }
        if let e = estimate, !e.ok || !e.fat32ok { return false }
        if musicBlocked { return false }
        return !describing
    }

    func build() {
        guard let py = pythonURL, !isBuilding else { return }
        log = []
        progress = 0
        say("phase.starting")
        result = nil
        errorText = nil
        errorMake = nil
        errorTexts = [:]
        phase = .running
        var req = request("build")
        req["lifeline"] = true
        if customStations {                              // only stations whose source is there (else a hard error)
            let avail = Set(stations.filter { $0.available }.map { $0.slot })
            req["stations"] = Array(picked.intersection(avail)).sorted()
        }
        do {
            buildJob = try EngineJob(python: py, request: req, onEvent: { [weak self] ev in self?.event(ev) },
                                     onExit: { [weak self] status in self?.finished(status) })
        } catch {
            phase = .failed
            let why = error.localizedDescription
            errorMake = { L.t("err.start", why) }
            errorText = L.t("err.start", why)
        }
    }

    private func event(_ ev: [String: Any]) {
        switch ev["t"] as? String {
        case "log":
            log.append(ev["text"] as? String ?? "")
        case "stderr":
            let t = ev["text"] as? String ?? ""
            if !t.trimmingCharacters(in: .whitespaces).isEmpty { log.append(t) }
        case "progress":
            progress = (ev["frac"] as? NSNumber)?.doubleValue ?? progress
            if let t = ev["text"] as? String {
                phaseKey = nil
                phaseText = t
            }
        case "result":
            if let d = ev["data"] as? [String: Any] {
                let cia = d["cia"] as? String ?? ""
                result = BuildResult(cia: cia, name: d["name"] as? String ?? (cia as NSString).lastPathComponent,
                                     txt: d["txt"] as? String, bytes: num(d["bytes"]),
                                     notes: d["notes"] as? [String] ?? [],
                                     notesAll: d["notes_all"] as? [String: [String]] ?? [:],
                                     stations: ((d["stations"] as? [[String: Any]]) ?? []).map {
                                         "a\(num($0["slot"])) \($0["name"] as? String ?? "")" })
                phase = .done
                progress = 1
                say("phase.done")
            }
        case "error":
            let t = ev["text"] as? String ?? ""
            if flag(ev["cancelled"]) {
                phase = .cancelled
                say("cancelled")
            } else {
                phase = .failed
                errorTexts = ev["texts"] as? [String: String] ?? [:]
                errorText = errorTexts[L.lang] ?? t
                say("phase.error")
                log.append(L.t("log.error", t))
            }
        default:
            break
        }
    }

    private func finished(_ status: Int32) {
        if phase == .running || phase == .cancelling {    // ended without a result or error line
            phase = phase == .cancelling ? .cancelled : .failed
            if phase == .failed {
                errorMake = { L.t("err.exit", status) }
                errorText = L.t("err.exit", status)
            } else {
                say("phase.stopped")
            }
        }
        buildJob = nil
        let waiting = afterBuild
        afterBuild = []
        waiting.forEach { $0() }
        describe()                                       // free space changed
    }

    /// stop the build; `then` runs once the engine has cleaned up and exited
    func cancelBuild(then: (() -> Void)? = nil) {
        guard let job = buildJob, isBuilding else {
            then?()
            return
        }
        if let t = then { afterBuild.append(t) }
        phase = .cancelling
        say("phase.cancelling")
        job.cancel()
        DispatchQueue.main.asyncAfter(deadline: .now() + 30) { [weak job] in job?.terminate() }
    }

    // ------------------------------------------------------------ pickers, Finder

    func choose(_ field: String) {
        let panel = NSOpenPanel()
        panel.canChooseFiles = !["mod", "out"].contains(field)
        panel.canChooseDirectories = ["mod", "out"].contains(field)
        panel.canCreateDirectories = field == "out"
        panel.allowsMultipleSelection = false
        panel.prompt = L.t("panel.prompt")
        panel.message = L.t("panel.\(field)")           // nds, iso, dsp, mod, out
        let current: String
        switch field {
        case "nds": current = nds
        case "iso": current = iso
        case "dsp": current = dsp
        case "mod": current = mod
        default: current = out
        }
        if !current.isEmpty {
            let u = URL(fileURLWithPath: (current as NSString).expandingTildeInPath)
            panel.directoryURL = panel.canChooseFiles ? u.deletingLastPathComponent() : u
        }
        guard panel.runModal() == .OK, let u = panel.url else { return }
        setPath(field, u.path)
    }

    func setPath(_ field: String, _ path: String) {
        switch field {
        case "nds": nds = path
        case "iso": iso = path
        case "dsp": dsp = path
        case "mod": mod = path
        default: out = path
        }
    }

    func reveal(_ path: String) {
        NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)])
    }

    func open(_ path: String) {
        NSWorkspace.shared.open(URL(fileURLWithPath: path))
    }
}
