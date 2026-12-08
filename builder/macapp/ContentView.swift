import AppKit
import SwiftUI
import UniformTypeIdentifiers

// The window: one column, top to bottom in the order the user fills it in.  Its own texts come from the table
// (Strings.swift, L.t) in the language of the RU | EN switch; the checks under each file come from the engine
// (build.describe), word for word, in the same language (every request carries "lang").

struct ContentView: View {
    @EnvironmentObject var m: BuildModel
    @State private var showLog = true
    @State private var showMore = false
    @AppStorage("lang") private var lang = L.system       // the switch; L.lang reads the same UserDefaults key

    var body: some View {
        let _ = lang                                      // every text below is read again when it changes
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                header
                pythonBox
                section(L.t("sec.game")) {
                    FileRow(field: "nds", path: $m.nds, hint: L.t("hint.nds"),
                            check: m.romCheck, optional: false)
                    Note(dumpNote)
                }
                section(L.t("sec.iso")) {
                    FileRow(field: "iso", path: $m.iso, hint: L.t("hint.iso"),
                            check: m.isoCheck, optional: true)
                    Note(L.t("note.iso"))
                }
                section(L.t("sec.stations")) { stationsBox }
                section(L.t("sec.kind")) { kindBox }
                section(L.t("sec.out")) {
                    FileRow(field: "out", path: $m.out, hint: L.t("hint.out"), check: nil, optional: false)
                    spaceBox
                }
                DisclosureGroup(L.t("more"), isExpanded: $showMore) { moreBox.padding(.top, 6) }
                buildBox
            }
            .padding(20)
        }
        .frame(minWidth: 720, minHeight: 640)
        .onChange(of: lang) { _ in m.languageChanged() }
        .onAppear {
            m.start()
            let args = CommandLine.arguments
            if let i = args.firstIndex(of: "--snapshot"), i + 1 < args.count {
                DispatchQueue.main.asyncAfter(deadline: .now() + 8) { AppDelegate.snapshot(to: args[i + 1]) }
            }
        }
    }

    // ------------------------------------------------------------ parts

    var header: some View {
        HStack(alignment: .center, spacing: 14) {
            Image(nsImage: NSApp.applicationIconImage).resizable().frame(width: 56, height: 56)
            VStack(alignment: .leading, spacing: 2) {
                Text("CTW Builder").font(.title.weight(.semibold))
                Text(L.t("header.sub"))
                    .foregroundColor(.secondary)
            }
            Spacer(minLength: 8)
            Picker("", selection: $lang) {
                Text("RU").tag("ru")
                Text("EN").tag("en")
            }
            .pickerStyle(.segmented).labelsHidden().fixedSize()
            .alignmentGuide(VerticalAlignment.center) { d in d[.top] + 28 }      // its top at the icon's top
        }
    }

    @ViewBuilder var pythonBox: some View {
        if m.pythonChecked && m.pythonURL == nil {
            Banner(color: .red, icon: "exclamationmark.triangle.fill") {
                VStack(alignment: .leading, spacing: 8) {
                    Text(L.t("py.none.title")).bold()
                    Text(L.t("py.none.text"))
                        .fixedSize(horizontal: false, vertical: true)
                    HStack {
                        Button(L.t("py.install")) { Engine.runQuiet("/usr/bin/xcode-select", ["--install"]) }
                        Button(L.t("py.again")) { m.start() }
                    }
                }
            }
        } else if let e = m.engineError {
            Banner(color: .red, icon: "exclamationmark.triangle.fill") { Text(e).fixedSize(horizontal: false, vertical: true) }
        }
        if m.slowDescribe {
            Banner(color: .orange, icon: "lock.fill") { accessHint }
        }
    }

    var accessHint: some View {
        Text(L.t("access.hint")).fixedSize(horizontal: false, vertical: true)
    }

    /// which forms of the dump this app takes: the engine says whether rom_delta.bin is inside (env encrypted_ok)
    var dumpNote: String {
        let game = L.t("dump.game")
        if !m.envLoaded { return game + L.t("dump.any") }
        return game + L.t(m.encryptedOK ? "dump.both" : "dump.decrypted")
    }

    var stationsBox: some View {
        VStack(alignment: .leading, spacing: 8) {
            if m.envLoaded && !m.musicTools {
                Banner(color: .orange, icon: "exclamationmark.triangle.fill") {
                    Text(L.t("music.notools", m.missingMusicTools.joined(separator: L.t("and"))))
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            if m.rosettaNeeded && !m.rosettaOK {
                Banner(color: .orange, icon: "exclamationmark.triangle.fill") {
                    VStack(alignment: .leading, spacing: 6) {
                        // the PSP image's own music goes through ffmpeg too (build.py _run), not only the stations
                        Text(L.t("rosetta.need"))
                            .fixedSize(horizontal: false, vertical: true)
                        Button(L.t(m.rosettaInstalling ? "rosetta.installing" : "rosetta.install")) { m.installRosetta() }
                            .disabled(m.rosettaInstalling)
                    }
                }
            }
            HStack {
                Text(L.t("stations.pick"))
                    .foregroundColor(.secondary)
                Spacer()
                Button(L.t("btn.default")) { m.pickDefault() }
                Button(L.t("btn.all")) { m.pickAll() }
                Button(L.t("btn.none")) { m.pickNone() }
            }
            .disabled(m.isBuilding)                       // like the checkboxes: the running build keeps its list
            if m.stations.isEmpty {
                Text(m.pythonURL == nil ? "" : L.t("stations.loading")).foregroundColor(.secondary)
            }
            let psp = m.stations.filter { $0.source == "psp" }
            let mod = m.stations.filter { $0.source != "psp" }
            if !psp.isEmpty {
                Text(L.t("stations.psp")).font(.headline).padding(.top, 4)
                stationGrid(psp)
            }
            if !mod.isEmpty || m.modRowInStations {
                Text(L.t("stations.mod")).font(.headline).padding(.top, 4)
                modLink
            }
            if m.modRowInStations {
                // no stations inside this app: the folder is asked for here, not under "more options"
                Text(L.t("mod.folder.title")).font(.subheadline)
                FileRow(field: "mod", path: $m.mod, hint: L.t("hint.mod.drop"), check: m.modCheck,
                        optional: true)
                Note(L.t("note.mod.none"))
            }
            if !mod.isEmpty {
                stationGrid(mod)
            }
            let chosen = m.chosen
            Text(L.t("stations.chosen", chosen.count) + (chosen.isEmpty ? "" :
                 L.t("stations.chosen.size", sizeText(chosen.reduce(0) { $0 + $1.bytes }))))
                .font(.callout).padding(.top, 2)
        }
    }

    /// where the mod's stations come from, with a link the default browser opens (NSWorkspace); shown with and
    /// without embedded stations
    var modLink: some View {
        VStack(alignment: .leading, spacing: 3) {
            Note(m.embedded.isEmpty ? L.t("modlink.none") : L.t("modlink.embedded", m.embedded.count))
            Button(action: {
                if let u = URL(string: Engine.modPage) { NSWorkspace.shared.open(u) }
            }) {
                Text(L.t("modlink.button")).font(.caption).underline()
            }
            .buttonStyle(.plain)
            .foregroundColor(.accentColor)
            .help(Engine.modPage)
            .onHover { inside in if inside { NSCursor.pointingHand.push() } else { NSCursor.pop() } }
        }
    }

    func stationGrid(_ list: [Station]) -> some View {
        LazyVGrid(columns: [GridItem(.flexible(), alignment: .leading), GridItem(.flexible(), alignment: .leading)],
                  alignment: .leading, spacing: 6) {
            ForEach(list) { s in
                Toggle(isOn: Binding(get: { m.isOn(s) }, set: { m.set(s, $0) })) {
                    VStack(alignment: .leading, spacing: 1) {
                        Text("a\(s.slot)  \(s.name)").fontWeight(.medium)
                        Text(detail(s)).font(.caption).foregroundColor(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                .toggleStyle(.checkbox)
                .disabled(!s.available || m.isBuilding)
            }
        }
    }

    /// the genre is the engine's text (describe, in the request's language: i18n.py GENRE_RU), the same one the
    /// browser window shows
    func detail(_ s: Station) -> String {
        var parts: [String] = []
        if !s.genre.isEmpty { parts.append(s.genre) }
        if s.available {
            parts.append(minutesText(s.seconds))
            parts.append(sizeText(s.bytes))
            parts.append(L.t(s.embedded ? "st.embedded" : (s.source == "psp" ? "st.frompsp" : "st.frommod")))
            if !s.isDefault { parts.append(L.t("st.long")) }
        } else {
            parts.append(L.t(s.source == "psp" ? "st.needpsp" :
                             (m.embedded.isEmpty ? (m.mod.isEmpty ? "st.needmod" : "st.notinmod") : "st.notinapp")))
        }
        return parts.joined(separator: " · ")
    }

    var kindBox: some View {
        VStack(alignment: .leading, spacing: 8) {
            Note(L.t("kind.note"))
            Toggle(isOn: $m.test) {
                VStack(alignment: .leading, spacing: 1) {
                    Text(L.t("kind.test"))
                    Text(L.t("kind.test.note"))
                        .font(.caption).foregroundColor(.secondary).fixedSize(horizontal: false, vertical: true)
                }
            }
            .toggleStyle(.checkbox)
            .disabled(m.isBuilding)
            if m.starterSaveAvailable {
                Toggle(isOn: $m.starterSave) {
                    VStack(alignment: .leading, spacing: 1) {
                        Text(L.t("kind.save"))
                        Text(L.t("kind.save.note"))
                            .font(.caption).foregroundColor(.secondary).fixedSize(horizontal: false, vertical: true)
                    }
                }
                .toggleStyle(.checkbox)
                .disabled(m.isBuilding)
            }
        }
    }

    @ViewBuilder var spaceBox: some View {
        if let e = m.estimate {
            VStack(alignment: .leading, spacing: 4) {
                Text(L.t("space.need", sizeText(e.peak), sizeText(e.final), sizeText(e.free)))
                    .fixedSize(horizontal: false, vertical: true)
                if let n = e.name {
                    Text(L.t("space.name", n)).font(.callout).fixedSize(horizontal: false, vertical: true)
                }
                if !e.ok {
                    Text(L.t("space.short", sizeText(e.peak - e.free)))
                        .foregroundColor(.red).bold().fixedSize(horizontal: false, vertical: true)
                }
                if !e.fat32ok {
                    Text(L.t("space.fat32"))
                        .foregroundColor(.red).fixedSize(horizontal: false, vertical: true)
                }
                Text(L.t("space.temp"))
                    .font(.caption).foregroundColor(.secondary)
            }
            .padding(10)
            .background(RoundedRectangle(cornerRadius: 8).fill((e.ok ? Color.gray : Color.red).opacity(0.08)))
        }
    }

    var moreBox: some View {
        VStack(alignment: .leading, spacing: 10) {
            if !m.modRowInStations {                      // with embedded stations: as before, an extra
                Text(L.t("more.mod.title")).font(.headline)
                FileRow(field: "mod", path: $m.mod, hint: L.t(m.embedded.isEmpty ? "hint.mod.more" : "hint.mod.optional"),
                        check: m.modCheck, optional: true)
                Note(L.t("note.mod.wins"))
            }
            Text(L.t("more.dsp.title")).font(.headline)
            FileRow(field: "dsp", path: $m.dsp, hint: L.t("hint.dsp"),
                    check: m.dspCheck, optional: true)
            Note(L.t("note.dsp"))
        }
    }

    var buildBox: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 14) {
                if m.isBuilding {
                    Button(action: { m.cancelBuild() }) { Text(L.t("btn.stop")).frame(minWidth: 110) }
                        .controlSize(.large)
                        .disabled(m.phase == .cancelling)
                } else {
                    Button(action: { m.build() }) { Text(L.t("btn.build")).frame(minWidth: 110) }
                        .controlSize(.large)
                        .keyboardShortcut(.defaultAction)
                        .disabled(!m.canBuild)
                }
                VStack(alignment: .leading, spacing: 4) {
                    ProgressView(value: m.progress)
                    Text(m.phaseText.isEmpty ? (m.canBuild ? L.t("ready") : waitingText) : m.phaseText)
                        .font(.callout).foregroundColor(.secondary).lineLimit(2)
                }
            }
            if m.isBuilding && m.progress < 0.03 {
                Note(L.t("note.allow"))
            }
            resultBox
            DisclosureGroup(L.t("log"), isExpanded: $showLog) {
                ScrollViewReader { proxy in
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: 1) {
                            ForEach(Array(m.log.enumerated()), id: \.offset) { item in
                                Text(item.element).font(.system(.caption, design: .monospaced))
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                    .textSelection(.enabled)
                            }
                            Color.clear.frame(height: 1).id("end")
                        }
                        .padding(6)
                    }
                    .frame(minHeight: 160, maxHeight: 260)
                    .background(RoundedRectangle(cornerRadius: 6).fill(Color.gray.opacity(0.08)))
                    .onChange(of: m.log.count) { _ in proxy.scrollTo("end", anchor: .bottom) }
                }
            }
        }
    }

    var waitingText: String {
        if m.pythonURL == nil { return "" }
        if m.romCheck?.ok != true { return L.t("wait.rom") }
        if m.musicBlocked { return L.t("wait.music", m.missingMusicTools.joined(separator: L.t("and"))) }
        if let e = m.estimate, !e.ok { return L.t("wait.space") }
        return L.t("wait.checking")
    }

    @ViewBuilder var resultBox: some View {
        switch m.phase {
        case .done:
            if let r = m.result {
                Banner(color: .green, icon: "checkmark.circle.fill") {
                    VStack(alignment: .leading, spacing: 8) {
                        Text(L.t("done.title", r.name, sizeText(r.bytes))).bold()
                            .fixedSize(horizontal: false, vertical: true)
                        if !r.stations.isEmpty {
                            Text(L.t("done.stations", r.stations.joined(separator: ", "))).font(.callout)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        HStack {
                            Button(L.t("btn.finder")) { m.reveal(r.cia) }
                            if let t = r.txt { Button(L.t("btn.memo")) { m.open(t) } }
                        }
                        Text(L.t("done.important")).bold().padding(.top, 2)
                        ForEach(Array(r.notesNow.enumerated()), id: \.offset) { n in
                            Text("• " + n.element).font(.callout).fixedSize(horizontal: false, vertical: true)
                        }
                        Text(L.t("done.private"))
                            .font(.caption).foregroundColor(.secondary)
                    }
                }
            }
        case .failed:
            Banner(color: .red, icon: "xmark.octagon.fill") {
                VStack(alignment: .leading, spacing: 4) {
                    Text(L.t("fail.title")).bold()
                    Text(m.errorText ?? "").fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
                    Text(L.t("fail.temp")).font(.caption).foregroundColor(.secondary)
                }
            }
        case .cancelled:
            Banner(color: .orange, icon: "stop.circle.fill") { Text(L.t("cancelled")) }
        default:
            EmptyView()
        }
    }

    func section<C: View>(_ title: String, @ViewBuilder _ content: () -> C) -> some View {
        GroupBox(label: Text(title).font(.headline)) {
            VStack(alignment: .leading, spacing: 8) { content() }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(6)
        }
    }
}

struct Note: View {
    let text: String
    init(_ text: String) { self.text = text }
    var body: some View {
        Text(text).font(.caption).foregroundColor(.secondary).fixedSize(horizontal: false, vertical: true)
    }
}

struct Banner<C: View>: View {
    let color: Color
    let icon: String
    let content: C
    init(color: Color, icon: String, @ViewBuilder content: () -> C) {
        self.color = color
        self.icon = icon
        self.content = content()
    }
    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: icon).foregroundColor(color).font(.title2)
            content
            Spacer(minLength: 0)
        }
        .padding(12)
        .background(RoundedRectangle(cornerRadius: 8).fill(color.opacity(0.1)))
        .overlay(RoundedRectangle(cornerRadius: 8).stroke(color.opacity(0.35)))
    }
}

/// a file or folder field: drop target + "Choose…", the engine's check underneath
struct FileRow: View {
    @EnvironmentObject var m: BuildModel
    let field: String
    @Binding var path: String
    let hint: String
    let check: Check?
    let optional: Bool
    @State private var targeted = false
    @AppStorage("lang") private var lang = L.system

    var body: some View {
        let _ = lang
        VStack(alignment: .leading, spacing: 5) {
            HStack(spacing: 8) {
                Image(systemName: field == "out" || field == "mod" ? "folder" : "doc")
                    .foregroundColor(.secondary)
                Text(path.isEmpty ? hint : (path as NSString).abbreviatingWithTildeInPath)
                    .foregroundColor(path.isEmpty ? .secondary : .primary)
                    .lineLimit(1).truncationMode(.middle)
                    .help(path)
                Spacer()
                if optional && !path.isEmpty {
                    Button(L.t("btn.remove")) { path = "" }.disabled(m.isBuilding)
                }
                Button(L.t("btn.choose")) { m.choose(field) }.disabled(m.isBuilding)
            }
            .padding(8)
            .background(RoundedRectangle(cornerRadius: 6)
                .strokeBorder(targeted ? Color.accentColor : Color.gray.opacity(0.4),
                              style: StrokeStyle(lineWidth: targeted ? 2 : 1, dash: path.isEmpty ? [5, 3] : [])))
            .onDrop(of: [UTType.fileURL], isTargeted: $targeted) { items in
                guard !m.isBuilding, let item = items.first else { return false }
                _ = item.loadObject(ofClass: URL.self) { url, _ in
                    if let u = url { DispatchQueue.main.async { m.setPath(field, u.path) } }
                }
                return true
            }
            if let c = check {
                HStack(alignment: .top, spacing: 6) {
                    Image(systemName: c.ok ? "checkmark.circle.fill" : "xmark.octagon.fill")
                        .foregroundColor(c.ok ? .green : .red)
                    Text(c.text).font(.callout).foregroundColor(c.ok ? .primary : .red)
                        .fixedSize(horizontal: false, vertical: true)
                        .textSelection(.enabled)
                }
            }
        }
    }
}
