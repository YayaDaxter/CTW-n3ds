import AppKit
import SwiftUI

// CTW Builder.app - the builder's Mac window (ctwbuild/macapp.py assembles the bundle).
//     "CTW Builder"                         the window
//     "CTW Builder" --selftest              no window: python, engine env, station list, a wrong .nds refused; exit 0/1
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
        if args.contains("--selftest") {
            exit(Headless.selftest())
        }
        if let i = args.firstIndex(of: "--headless"), i + 1 < args.count {
            exit(Headless.build(requestFile: args[i + 1]))
        }
        CTWBuilderApp.main()
    }
}

struct CTWBuilderApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) var delegate
    @ObservedObject private var model = BuildModel.shared

    var body: some Scene {
        WindowGroup("CTW Builder") {
            ContentView().environmentObject(model)
        }
        .commands {
            CommandGroup(replacing: .appInfo) {
                Button("О программе CTW Builder") { AppDelegate.showAbout() }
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
        a.messageText = "Идёт сборка"
        a.informativeText = "Остановить сборку и выйти? Временные файлы будут удалены, готового файла не будет."
        a.addButton(withTitle: "Остановить и выйти")
        a.addButton(withTitle: "Продолжить сборку")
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

    static func showAbout() {
        let credits = """
        Сборщик порта GTA Chinatown Wars (Nintendo DS) для New 3DS. Делает файл .cia из вашей копии игры; всё \
        делается на этом Mac, в интернет ничего не отправляется.

        Только для личного использования. Программу и всё, что она делает, не выкладывайте и не передавайте: \
        внутри чужая музыка радио-мода, файл rom_delta.bin (сделан из данных игры) и чужие программы.

        Чужие программы внутри: makerom (Project_CTR, MIT), bannertool (Steveice10, MIT), ffmpeg (FFmpeg, GPL). \
        Музыка станций - файлы радио-мода GTA IV, без изменений. Значок нарисован для этой программы.
        """
        NSApp.activate(ignoringOtherApps: true)
        NSApp.orderFrontStandardAboutPanel(options: [
            .applicationName: "CTW Builder",
            .applicationVersion: "версия \(Engine.tag)",
            .version: "",
            .credits: NSAttributedString(string: credits, attributes: [.font: NSFont.systemFont(ofSize: 11),
                                                                       .foregroundColor: NSColor.labelColor]),
        ])
    }
}
