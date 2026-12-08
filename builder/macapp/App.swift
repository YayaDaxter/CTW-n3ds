import AppKit
import SwiftUI

// CTW Builder.app - the builder's Mac window (ctwbuild/macapp.py assembles the bundle).
//     "CTW Builder"                         the window
//     "CTW Builder" --selftest              no window: the text table (both languages), python, engine env, station
//                                           list, a wrong .nds refused; exit 0/1; prints the python it ran on.
//                                           With --require-bundled-python it fails unless that is the app's own
//                                           Contents/Resources/python/bin/python3.  With --lang en (or ru) every
//                                           request carries that "lang" (without it none: the engine's default)
//     "CTW Builder" --headless REQUEST.json no window: a whole build through the window's engine path, log on stdout
//     "CTW Builder" --render-iconset DIR    draws AppIcon.iconset (macapp.py runs it before iconutil)
//     "CTW Builder" --snapshot FILE.png     the window as usual, then (8 s later) its own picture into FILE.png and
//                                           quit: a look at the window without screen-recording permission

@main
enum Launcher {
    static func main() {
        signal(SIGPIPE, SIG_IGN)         // writing "cancel" to an engine that has just exited must not kill the app
        let args = CommandLine.arguments
        if let i = args.firstIndex(of: "--render-iconset"), i + 1 < args.count {
            exit(Icon.renderSet(to: args[i + 1]))
        }
        var lang: String?
        if let i = args.firstIndex(of: "--lang"), i + 1 < args.count {
            lang = args[i + 1]
        }
        if args.contains("--selftest") {
            exit(Headless.selftest(requireBundled: args.contains("--require-bundled-python"), lang: lang))
        }
        if let i = args.firstIndex(of: "--headless"), i + 1 < args.count {
            exit(Headless.build(requestFile: args[i + 1], lang: lang))
        }
        CTWBuilderApp.main()
    }
}

struct CTWBuilderApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) var delegate
    @ObservedObject private var model = BuildModel.shared
    @AppStorage("lang") private var lang = L.system

    var body: some Scene {
        WindowGroup("CTW Builder") {
            ContentView().environmentObject(model)
        }
        .commands {
            CommandGroup(replacing: .appInfo) {
                let _ = lang
                Button(L.t("menu.about")) { AppDelegate.showAbout() }
            }
            CommandGroup(replacing: .newItem) {}                // one window: no "New window"
        }
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate {
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    /// quitting during a build: ask, then stop it and wait until the engine has removed its temporary files
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        let m = BuildModel.shared
        guard m.isBuilding else { return .terminateNow }
        let a = NSAlert()
        a.alertStyle = .warning
        a.messageText = L.t("quit.title")
        a.informativeText = L.t("quit.text")
        a.addButton(withTitle: L.t("quit.stop"))
        a.addButton(withTitle: L.t("quit.continue"))
        guard a.runModal() == .alertFirstButtonReturn else { return .terminateCancel }
        m.cancelBuild { NSApp.reply(toApplicationShouldTerminate: true) }
        return .terminateLater
    }

    /// --snapshot: draw the window's content (as the app itself renders it) into a PNG, then quit; the window is
    /// made tall enough first so the picture shows every section
    static func snapshot(to path: String) {
        guard let w = NSApp.windows.first(where: { $0.isVisible && $0.contentView != nil }) else {
            print("FAILED: no window to draw")
            exit(1)
        }
        w.setContentSize(NSSize(width: 860, height: 1880))
        // light look for the picture: cacheDisplay draws no window background, so dark mode's white text on the
        // transparent PNG was invisible (2026-12-05)
        w.appearance = NSAppearance(named: .aqua)
        DispatchQueue.main.asyncAfter(deadline: .now() + 1) { drawWindow(w, to: path) }
    }

    static func drawWindow(_ w: NSWindow, to path: String) {
        func scrollView(_ v: NSView) -> NSScrollView? {
            if let s = v as? NSScrollView { return s }
            for c in v.subviews { if let s = scrollView(c) { return s } }
            return nil
        }
        // the whole scrolling column when there is one (the screen limits the window's height), else the window
        let whole = w.contentView.flatMap { scrollView($0)?.documentView } ?? w.contentView
        guard let v = whole, let rep = v.bitmapImageRepForCachingDisplay(in: v.bounds) else {
            print("FAILED: no window to draw")
            exit(1)
        }
        v.cacheDisplay(in: v.bounds, to: rep)
        do {
            try rep.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: path))
        } catch {
            print("FAILED: \(error)")
            exit(1)
        }
        NSApp.terminate(nil)
    }

    /// a public app made with the stations pack (ctw.py app --public --stations-pack): third-party music inside
    static var hasStations: Bool {
        FileManager.default.fileExists(atPath: Engine.resources.appendingPathComponent("stations/index.json").path)
    }

    /// the public app's text (Strings.swift about.intro, about.pub.*): nothing private is inside it, so only the
    /// result is called private
    static var publicCredits: String {
        var t = L.t("about.intro") + "\n\n" + L.t(hasStations ? "about.pub.nogame.stations" : "about.pub.nogame")
            + " " + L.t("about.pub.result") + "\n\n" + L.t("about.pub.tools")
        if FileManager.default.fileExists(atPath: Engine.resources.appendingPathComponent("licenses").path) {
            t += "\n\n" + L.t("about.pub.licenses")
        }
        if hasStations { t += "\n\n" + L.t("about.stations", Engine.modPage) }
        return t
    }

    static var privateCredits: String {
        L.t("about.intro") + "\n\n" + L.t("about.priv.private") + "\n\n" + L.t("about.priv.tools")
    }

    /// the panel in the window's language: the copyright line too (Info.plist's follows the system language)
    static func showAbout() {
        let credits = Engine.isPublic ? publicCredits : privateCredits
        NSApp.activate(ignoringOtherApps: true)
        NSApp.orderFrontStandardAboutPanel(options: [
            .applicationName: "CTW Builder",
            .applicationVersion: L.t("about.version", Engine.tag),
            .version: "",
            NSApplication.AboutPanelOptionKey(rawValue: "Copyright"):
                L.t(Engine.isPublic ? "about.pub.copyright" : "about.priv.copyright"),
            .credits: NSAttributedString(string: credits, attributes: [.font: NSFont.systemFont(ofSize: 11),
                                                                       .foregroundColor: NSColor.labelColor]),
        ])
    }
}
