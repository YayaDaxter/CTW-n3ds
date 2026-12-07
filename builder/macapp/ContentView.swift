import AppKit
import SwiftUI
import UniformTypeIdentifiers

// The window: one column, top to bottom in the order the user fills it in.  All texts Russian (the user's
// language); the checks under each file come from the engine (build.describe), word for word.

struct ContentView: View {
    @EnvironmentObject var m: BuildModel
    @State private var showLog = true
    @State private var showMore = false

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                header
                pythonBox
                section("1. Файл игры") {
                    FileRow(field: "nds", path: $m.nds, hint: "Перетащите сюда файл .nds или нажмите «Выбрать…»",
                            check: m.romCheck, optional: false)
                    Note("GTA Chinatown Wars для Nintendo DS, Европа (YGXP), ревизия 0. Подойдёт любой вид дампа "
                         + "(и «обычный», и расшифрованный) и .zip с ним.")
                }
                section("2. Образ PSP-версии (по желанию)") {
                    FileRow(field: "iso", path: $m.iso, hint: "Перетащите сюда .iso или .cso - или оставьте пустым",
                            check: m.isoCheck, optional: true)
                    Note("Даёт музыку и звуки в лучшем качестве и 6 станций PSP.")
                }
                section("3. Радиостанции") { stationsBox }
                section("4. Вид сборки") { kindBox }
                section("5. Куда положить результат") {
                    FileRow(field: "out", path: $m.out, hint: "Выберите папку", check: nil, optional: false)
                    spaceBox
                }
                DisclosureGroup("Дополнительно", isExpanded: $showMore) { moreBox.padding(.top, 6) }
                buildBox
            }
            .padding(20)
        }
        .frame(minWidth: 720, minHeight: 640)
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
                Text("Собирает GTA Chinatown Wars для New 3DS из вашей копии игры. Всё делается на этом Mac.")
                    .foregroundColor(.secondary)
            }
        }
    }

    @ViewBuilder var pythonBox: some View {
        if m.pythonChecked && m.pythonURL == nil {
            Banner(color: .red, icon: "exclamationmark.triangle.fill") {
                VStack(alignment: .leading, spacing: 8) {
                    Text("Нет Python - без него сборщик не работает.").bold()
                    Text("Python появляется вместе с «инструментами командной строки» Apple (Command Line Tools). "
                         + "Нажмите «Установить», подтвердите в окне Apple и дождитесь конца установки.")
                        .fixedSize(horizontal: false, vertical: true)
                    HStack {
                        Button("Установить инструменты Apple") { Engine.runQuiet("/usr/bin/xcode-select", ["--install"]) }
                        Button("Проверить снова") { m.start() }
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
        Text("Проверяю файлы... Если macOS спрашивает, можно ли программе «CTW Builder» открыть папку («Загрузки», "
             + "«Документы», «Рабочий стол» или флешку), нажмите «Разрешить» - иначе программа не сможет прочитать "
             + "ваши файлы.").fixedSize(horizontal: false, vertical: true)
    }

    var stationsBox: some View {
        VStack(alignment: .leading, spacing: 8) {
            if m.rosettaNeeded && !m.rosettaOK {
                Banner(color: .orange, icon: "exclamationmark.triangle.fill") {
                    VStack(alignment: .leading, spacing: 6) {
                        // the PSP image's own music goes through ffmpeg too (build.py _run), not only the stations
                        Text("Для перевода музыки нужна Rosetta (программа Apple). Без неё можно собрать игру только "
                             + "с родным звуком DS (снимите все галочки и уберите образ PSP).")
                            .fixedSize(horizontal: false, vertical: true)
                        Button(m.rosettaInstalling ? "Устанавливаю..." : "Установить Rosetta") { m.installRosetta() }
                            .disabled(m.rosettaInstalling)
                    }
                }
            }
            HStack {
                Text("Отметьте станции, которые будут в машинах (после пяти станций самой игры).")
                    .foregroundColor(.secondary)
                Spacer()
                Button("Обычные") { m.pickDefault() }
                Button("Все") { m.pickAll() }
                Button("Ни одной") { m.pickNone() }
            }
            .disabled(m.isBuilding)                       // like the checkboxes: the running build keeps its list
            if m.stations.isEmpty {
                Text(m.pythonURL == nil ? "" : "Загружаю список...").foregroundColor(.secondary)
            }
            let psp = m.stations.filter { $0.source == "psp" }
            let mod = m.stations.filter { $0.source != "psp" }
            if !psp.isEmpty {
                Text("Станции PSP (из образа PSP)").font(.headline).padding(.top, 4)
                stationGrid(psp)
            }
            if !mod.isEmpty {
                Text("Станции радио-мода GTA IV").font(.headline).padding(.top, 4)
                stationGrid(mod)
            }
            let chosen = m.chosen
            Text("Выбрано станций: \(chosen.count)" + (chosen.isEmpty ? "" :
                 ", музыка этих станций ≈ \(sizeText(chosen.reduce(0) { $0 + $1.bytes }))"))
                .font(.callout).padding(.top, 2)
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

    /// the profile's genres are English notes for us; the window says them in Russian (fixed slots, profile
    /// extra_stations); an unknown slot falls back to the profile's text
    static let genreRU: [Int: String] = [
        30: "метал", 31: "китайская классика", 32: "электроника", 33: "арабский хип-хоп", 34: "пост-рок",
        35: "", 36: "дэнсхолл (GTA IV)", 37: "электро / EBM (GTA IV)", 38: "русская музыка (GTA IV)",
        39: "фанк (GTA IV)", 40: "эмбиент (GTA IV)", 41: "классический хип-хоп (GTA IV)", 42: "джаз (GTA IV)",
        43: "станция GTA IV", 44: "станция GTA IV", 45: "станция GTA IV", 46: "станция GTA IV",
    ]

    func detail(_ s: Station) -> String {
        var parts: [String] = []
        let genre = ContentView.genreRU[s.slot] ?? s.genre
        if !genre.isEmpty { parts.append(genre) }
        if s.available {
            parts.append(minutesText(s.seconds))
            parts.append(sizeText(s.bytes))
            parts.append(s.embedded ? "встроена в программу" : (s.source == "psp" ? "из образа PSP" : "из папки мода"))
            if !s.isDefault { parts.append("очень длинная, обычно выключена") }
        } else {
            parts.append(s.source == "psp" ? "нужен образ PSP" :
                         (m.embedded.isEmpty ? "нужна папка мода" : "нет в программе: нужна своя папка мода"))
        }
        return parts.joined(separator: " · ")
    }

    var kindBox: some View {
        VStack(alignment: .leading, spacing: 8) {
            Note("Получится один файл .cia: игра, музыка и станции - всё внутри. Скопировать на карту и установить. "
                 + "Сохранение игра хранит внутри себя (перенести его можно через меню ZL+ZR).")
            Toggle(isOn: $m.test) {
                VStack(alignment: .leading, spacing: 1) {
                    Text("Тестовая версия")
                    Text("Пишет логи и отметки ошибок в папку 3ds/ctw_logs на SD-карте и добавляет страницу TEST "
                         + "в меню ZL+ZR. Для обычной игры не нужна.")
                        .font(.caption).foregroundColor(.secondary).fixedSize(horizontal: false, vertical: true)
                }
            }
            .toggleStyle(.checkbox)
            .disabled(m.isBuilding)
            if m.starterSaveAvailable {
                Toggle(isOn: $m.starterSave) {
                    VStack(alignment: .leading, spacing: 1) {
                        Text("Начать с тестового сохранения (всё открыто, 100 %)")
                        Text("Только для проверки: игра начнётся с пройденным сюжетом. Своё сохранение не заменяется.")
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
                Text("Во время сборки нужно ≈ \(sizeText(e.peak)) на диске, после сборки останется ≈ "
                     + "\(sizeText(e.final)) (файл .cia). Свободно на диске: \(sizeText(e.free)).")
                    .fixedSize(horizontal: false, vertical: true)
                if let n = e.name {
                    Text("Имя файла: \(n)").font(.callout).fixedSize(horizontal: false, vertical: true)
                }
                if !e.ok {
                    Text("Не хватает места: освободите ещё ≈ \(sizeText(e.peak - e.free)) или выберите папку на другом диске.")
                        .foregroundColor(.red).bold().fixedSize(horizontal: false, vertical: true)
                }
                if !e.fat32ok {
                    Text("Файл .cia получится больше 4 ГБ и не поместится на SD-карту консоли: уберите часть станций.")
                        .foregroundColor(.red).fixedSize(horizontal: false, vertical: true)
                }
                Text("Временные файлы удаляются сразу после сборки - остаётся только результат. Прежние сборки "
                     + "в этой папке не перезаписываются.")
                    .font(.caption).foregroundColor(.secondary)
            }
            .padding(10)
            .background(RoundedRectangle(cornerRadius: 8).fill((e.ok ? Color.gray : Color.red).opacity(0.08)))
        }
    }

    var moreBox: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Своя папка радио-мода (вместо встроенных станций)").font(.headline)
            FileRow(field: "mod", path: $m.mod, hint: m.embedded.isEmpty ? "Папка с файлами .at3" :
                        "Не нужна: станции мода уже встроены в программу", check: m.modCheck, optional: true)
            Text("Звуковая прошивка dspfirm.cdc с вашей консоли").font(.headline)
            FileRow(field: "dsp", path: $m.dsp, hint: "Обычно не нужна: она уже лежит на SD-карте (3ds/dspfirm.cdc)",
                    check: m.dspCheck, optional: true)
            Note("Если на карте её нет: меню Luma (L + вниз + Select) -> Miscellaneous options -> Dump DSP firmware.")
        }
    }

    var buildBox: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 14) {
                if m.isBuilding {
                    Button(action: { m.cancelBuild() }) { Text("Остановить").frame(minWidth: 110) }
                        .controlSize(.large)
                        .disabled(m.phase == .cancelling)
                } else {
                    Button(action: { m.build() }) { Text("Собрать").frame(minWidth: 110) }
                        .controlSize(.large)
                        .keyboardShortcut(.defaultAction)
                        .disabled(!m.canBuild)
                }
                VStack(alignment: .leading, spacing: 4) {
                    ProgressView(value: m.progress)
                    Text(m.phaseText.isEmpty ? (m.canBuild ? "Всё готово к сборке." : waitingText) : m.phaseText)
                        .font(.callout).foregroundColor(.secondary).lineLimit(2)
                }
            }
            if m.isBuilding && m.progress < 0.03 {
                Note("Если macOS спросит разрешение на доступ к папке - нажмите «Разрешить».")
            }
            resultBox
            DisclosureGroup("Журнал", isExpanded: $showLog) {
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
        if m.romCheck?.ok != true { return "Выберите файл игры." }
        if let e = m.estimate, !e.ok { return "Не хватает места на диске." }
        return "Проверяю файлы..."
    }

    @ViewBuilder var resultBox: some View {
        switch m.phase {
        case .done:
            if let r = m.result {
                Banner(color: .green, icon: "checkmark.circle.fill") {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("Готово! \(r.name) - \(sizeText(r.bytes))").bold()
                            .fixedSize(horizontal: false, vertical: true)
                        if !r.stations.isEmpty {
                            Text("Станции: " + r.stations.joined(separator: ", ")).font(.callout)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        HStack {
                            Button("Показать в Finder") { m.reveal(r.cia) }
                            if let t = r.txt { Button("Открыть памятку") { m.open(t) } }
                        }
                        Text("Важно:").bold().padding(.top, 2)
                        ForEach(Array(r.notes.enumerated()), id: \.offset) { n in
                            Text("• " + n.element).font(.callout).fixedSize(horizontal: false, vertical: true)
                        }
                        Text("Файл сделан из вашей копии игры: никому не передавайте и не выкладывайте.")
                            .font(.caption).foregroundColor(.secondary)
                    }
                }
            }
        case .failed:
            Banner(color: .red, icon: "xmark.octagon.fill") {
                VStack(alignment: .leading, spacing: 4) {
                    Text("Сборка не получилась").bold()
                    Text(m.errorText ?? "").fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
                    Text("Временные файлы удалены.").font(.caption).foregroundColor(.secondary)
                }
            }
        case .cancelled:
            Banner(color: .orange, icon: "stop.circle.fill") { Text("Сборка остановлена. Временные файлы удалены.") }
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

/// a file or folder field: drop target + "Выбрать…", the engine's check underneath
struct FileRow: View {
    @EnvironmentObject var m: BuildModel
    let field: String
    @Binding var path: String
    let hint: String
    let check: Check?
    let optional: Bool
    @State private var targeted = false

    var body: some View {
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
                    Button("Убрать") { path = "" }.disabled(m.isBuilding)
                }
                Button("Выбрать…") { m.choose(field) }.disabled(m.isBuilding)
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
