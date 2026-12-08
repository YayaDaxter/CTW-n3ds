import Foundation

// The window's own texts, Russian and English, in one table (no .strings files): L.t("key", args...) gives the
// text in the current language, {0} {1} ... are the arguments.  This is the only Swift file with Cyrillic string
// literals (tests/test_builder.py MacLanguage scans the others and checks that every key used is here).
// The language: the RU | EN switch (UserDefaults "lang"), before the first choice the system's (Russian system
// language -> ru, anything else -> en).  The engine's texts come in the same language: every request carries "lang".

struct Row {
    let key: String
    let ru: String
    let en: String
    init(_ key: String, _ ru: String, _ en: String) {
        self.key = key
        self.ru = ru
        self.en = en
    }
}

enum L {
    static let langs = ["ru", "en"]
    static var forced: String?                            // --lang (headless runs): wins over the kept choice

    static var system: String {
        (Locale.preferredLanguages.first ?? "en").lowercased().hasPrefix("ru") ? "ru" : "en"
    }

    static var lang: String {
        if let f = forced { return f }
        if let s = UserDefaults.standard.string(forKey: "lang"), langs.contains(s) { return s }
        return system
    }

    static let table: [String: Row] = Dictionary(rows.map { ($0.key, $0) }, uniquingKeysWith: { a, _ in a })

    /// the text of `key` in the current language; an unknown key comes back as it is (the unit test finds those)
    static func t(_ key: String, _ args: Any...) -> String {
        guard let r = table[key] else { return key }
        var s = lang == "ru" ? r.ru : r.en
        for (i, a) in args.enumerated() { s = s.replacingOccurrences(of: "{\(i)}", with: "\(a)") }
        return s
    }

    static func placeholders(_ s: String) -> [String] {
        (0..<10).map { "{\($0)}" }.filter { s.contains($0) }
    }

    static func cyrillic(_ s: String) -> Bool {
        s.unicodeScalars.contains { (0x400...0x4FF).contains($0.value) }
    }

    /// --selftest: every key once, both languages filled, the same {n} in both, no Russian left in the English
    static func problems() -> [String] {
        var bad: [String] = []
        var seen = Set<String>()
        for r in rows {
            if !seen.insert(r.key).inserted { bad.append("text \(r.key): twice in the table") }
            if r.ru.isEmpty { bad.append("text \(r.key): no Russian") }
            if r.en.isEmpty { bad.append("text \(r.key): no English") }
            if cyrillic(r.en) { bad.append("text \(r.key): Cyrillic in the English") }
            if placeholders(r.ru) != placeholders(r.en) { bad.append("text \(r.key): {n} differ between ru and en") }
        }
        return bad
    }

    static let rows: [Row] = [
        // ---------------------------------------------------------------- units
        Row("unit.gb", "ГБ", "GB"),
        Row("unit.mb", "МБ", "MB"),
        Row("unit.h", "ч", "h"),
        Row("unit.min", "мин", "min"),
        Row("unit.point", ",", "."),
        Row("and", " и ", " and "),

        // ---------------------------------------------------------------- the window: header, python, access
        Row("header.sub",
            "Собирает GTA Chinatown Wars для New 3DS из вашей копии игры. Всё делается на этом Mac.",
            "Builds GTA Chinatown Wars for the New 3DS from your copy of the game. Everything is done on this Mac."),
        Row("py.none.title", "Нет Python - без него сборщик не работает.",
            "No Python - the builder does not work without it."),
        Row("py.none.text",
            "Python появляется вместе с «инструментами командной строки» Apple (Command Line Tools). "
            + "Нажмите «Установить», подтвердите в окне Apple и дождитесь конца установки.",
            "Python comes with Apple's Command Line Tools. Click “Install”, confirm in Apple's window and wait "
            + "until the installation ends."),
        Row("py.install", "Установить инструменты Apple", "Install Apple's tools"),
        Row("py.again", "Проверить снова", "Check again"),
        Row("access.hint",
            "Проверяю файлы... Если macOS спрашивает, можно ли программе «CTW Builder» открыть папку («Загрузки», "
            + "«Документы», «Рабочий стол» или флешку), нажмите «Разрешить» - иначе программа не сможет прочитать "
            + "ваши файлы.",
            "Checking the files... If macOS asks whether “CTW Builder” may open a folder (Downloads, Documents, "
            + "Desktop or a removable drive), click “Allow” - otherwise the app cannot read your files."),
        Row("err.engine", "Сборщик внутри программы не запустился. {0}",
            "The builder inside the app did not start. {0}"),
        Row("err.python", "Не удалось запустить Python: {0}", "Python could not be started: {0}"),

        // ---------------------------------------------------------------- sections 1, 2, 5
        Row("sec.game", "1. Файл игры", "1. Game file"),
        Row("hint.nds", "Перетащите сюда файл .nds или нажмите «Выбрать…»",
            "Drop the .nds file here or click “Choose…”"),
        Row("dump.game", "GTA Chinatown Wars для Nintendo DS, Европа (YGXP), ревизия 0. ",
            "GTA Chinatown Wars for Nintendo DS, Europe (YGXP), revision 0. "),
        Row("dump.any", "Подойдёт файл .nds или .zip с ним.", "An .nds file or a .zip with it will do."),
        Row("dump.both", "Подойдёт любой вид дампа (и «обычный», и расшифрованный) и .zip с ним.",
            "Any kind of dump will do (both the “regular” and the decrypted one), and a .zip with it."),
        Row("dump.decrypted",
            "Нужен расшифрованный дамп (.nds или .zip с ним): «обычный» (зашифрованный) дамп эта программа не "
            + "принимает.",
            "A decrypted dump is needed (.nds or a .zip with it): this app does not take a “regular” (encrypted) "
            + "dump."),
        Row("sec.iso", "2. Образ PSP-версии (по желанию)", "2. PSP version image (optional)"),
        Row("hint.iso", "Перетащите сюда .iso или .cso - или оставьте пустым",
            "Drop an .iso or .cso here - or leave it empty"),
        Row("note.iso", "Даёт музыку и звуки в лучшем качестве и 6 станций PSP.",
            "Gives the music and sounds in better quality and the 6 PSP stations."),
        Row("sec.out", "5. Куда положить результат", "5. Where to put the result"),
        Row("hint.out", "Выберите папку", "Choose a folder"),
        Row("btn.remove", "Убрать", "Remove"),
        Row("btn.choose", "Выбрать…", "Choose…"),

        // ---------------------------------------------------------------- section 3: stations
        Row("sec.stations", "3. Радиостанции", "3. Radio stations"),
        Row("music.notools",
            "В этой копии программы нет {0}: музыку PSP и радиостанции она добавить не может. Собрать можно только "
            + "игру с родным звуком DS - без образа PSP и без станций.",
            "This copy of the app has no {0}: it cannot add the PSP music or the radio stations. Only the game "
            + "with its own DS sound can be built - without the PSP image and without stations."),
        Row("rosetta.need",
            "Для перевода музыки нужна Rosetta (программа Apple). Без неё можно собрать игру только "
            + "с родным звуком DS (снимите все галочки и уберите образ PSP).",
            "Converting the music needs Rosetta (Apple's software). Without it the game can be built only with "
            + "its own DS sound (untick every station and remove the PSP image)."),
        Row("rosetta.installing", "Устанавливаю...", "Installing..."),
        Row("rosetta.install", "Установить Rosetta", "Install Rosetta"),
        Row("rosetta.log.start", "Устанавливаю Rosetta (программа Apple)...",
            "Installing Rosetta (Apple's software)..."),
        Row("rosetta.log.ok", "Rosetta установлена.", "Rosetta is installed."),
        Row("rosetta.log.fail",
            "Rosetta не установилась. Откройте программу «Терминал» и выполните: "
            + "softwareupdate --install-rosetta --agree-to-license",
            "Rosetta was not installed. Open the Terminal app and run: "
            + "softwareupdate --install-rosetta --agree-to-license"),
        Row("stations.pick", "Отметьте станции, которые будут в машинах (после пяти станций самой игры).",
            "Tick the stations that will play in the cars (after the game's own five stations)."),
        Row("btn.default", "Обычные", "Default"),
        Row("btn.all", "Все", "All"),
        Row("btn.none", "Ни одной", "None"),
        Row("stations.loading", "Загружаю список...", "Loading the list..."),
        Row("stations.psp", "Станции PSP (из образа PSP)", "PSP stations (from the PSP image)"),
        Row("stations.mod", "Станции радио-мода GTA IV", "Stations of the GTA IV radio mod"),
        Row("mod.folder.title", "Папка радио-мода (по желанию)", "Radio mod folder (optional)"),
        Row("hint.mod.drop", "Перетащите сюда папку мода с файлами .at3 - или оставьте пустым",
            "Drop the mod folder with the .at3 files here - or leave it empty"),
        Row("note.mod.none",
            "Музыки мода в программе нет. Станции ниже появятся в игре, если указать папку радио-мода: "
            + "в ней лежат RADIO1.at3, DFA.at3 и другие (обычно это папка Audio).",
            "The app has no mod music. The stations below get into the game when the radio mod folder is given: "
            + "it holds RADIO1.at3, DFA.at3 and others (usually the Audio folder)."),
        Row("stations.chosen", "Выбрано станций: {0}", "Stations chosen: {0}"),
        Row("stations.chosen.size", ", музыка этих станций ≈ {0}", ", their music ≈ {0}"),
        Row("modlink.none",
            "Эти станции взяты из фанатского радио-мода (станции GTA IV и EFLC). Музыки мода в программе нет: "
            + "чтобы добавить их, скачайте мод со страницы мода и укажите его папку.",
            "These stations come from a fan-made radio mod (GTA IV and EFLC stations). The app has no mod music: "
            + "to add them, download the mod from the mod's page and give its folder."),
        Row("modlink.embedded",
            "Эти станции взяты из фанатского радио-мода (станции GTA IV и EFLC). Встроено станций: "
            + "{0}. Ещё четыре (очень длинные) появятся, если скачать мод со страницы мода и "
            + "указать его папку в разделе «Дополнительно».",
            "These stations come from a fan-made radio mod (GTA IV and EFLC stations). Stations built in: "
            + "{0}. Four more (very long ones) appear when the mod is downloaded from the mod's page and "
            + "its folder is given under “More options”."),
        Row("modlink.button", "страница мода", "the mod's page"),
        Row("st.embedded", "встроена в программу", "built into the app"),
        Row("st.frompsp", "из образа PSP", "from the PSP image"),
        Row("st.frommod", "из папки мода", "from the mod folder"),
        Row("st.long", "очень длинная, обычно выключена", "very long, off by default"),
        Row("st.needpsp", "нужен образ PSP", "needs the PSP image"),
        Row("st.needmod", "нужна папка мода", "needs the mod folder"),
        Row("st.notinmod", "в папке мода её нет", "not in the mod folder"),
        Row("st.notinapp", "нет в программе: нужна своя папка мода", "not in the app: needs your own mod folder"),

        // ---------------------------------------------------------------- section 4: the kind of build
        Row("sec.kind", "4. Вид сборки", "4. Build type"),
        Row("kind.note",
            "Получится один файл .cia: игра, музыка и станции - всё внутри. Скопировать на карту и установить. "
            + "Сохранение игра хранит внутри себя (перенести его можно через меню ZL+ZR).",
            "The result is one .cia file: the game, the music and the stations are all inside. Copy it to the card "
            + "and install it. The game keeps its save inside itself (the ZL+ZR menu can move it)."),
        Row("kind.test", "Тестовая версия", "Test version"),
        Row("kind.test.note",
            "Пишет логи и отметки ошибок в папку 3ds/ctw_logs на SD-карте и добавляет страницу TEST "
            + "в меню ZL+ZR. Для обычной игры не нужна.",
            "Writes logs and error marks into the 3ds/ctw_logs folder on the SD card and adds the TEST page "
            + "to the ZL+ZR menu. Not needed for ordinary play."),
        Row("kind.save", "Начать с тестового сохранения (всё открыто, 100 %)",
            "Start from the test save (everything unlocked, 100 %)"),
        Row("kind.save.note",
            "Только для проверки: игра начнётся с пройденным сюжетом. Своё сохранение не заменяется.",
            "For checking only: the game starts with the story completed. Your own save is not replaced."),

        // ---------------------------------------------------------------- disk space
        Row("space.need",
            "Во время сборки нужно ≈ {0} на диске, после сборки останется ≈ "
            + "{1} (файл .cia). Свободно на диске: {2}.",
            "The build needs ≈ {0} on the disk, afterwards ≈ {1} stays (the .cia file). Free on the disk: {2}."),
        Row("space.name", "Имя файла: {0}", "File name: {0}"),
        Row("space.short", "Не хватает места: освободите ещё ≈ {0} или выберите папку на другом диске.",
            "Not enough space: free ≈ {0} more or choose a folder on another disk."),
        Row("space.fat32",
            "Файл .cia получится больше 4 ГБ и не поместится на SD-карту консоли: уберите часть станций.",
            "The .cia file would be larger than 4 GB and would not fit on the console's SD card: remove some "
            + "stations."),
        Row("space.temp",
            "Временные файлы удаляются сразу после сборки - остаётся только результат. Прежние сборки "
            + "в этой папке не перезаписываются.",
            "Temporary files are deleted right after the build - only the result stays. Earlier builds in this "
            + "folder are not overwritten."),

        // ---------------------------------------------------------------- more options
        Row("more", "Дополнительно", "More options"),
        Row("more.mod.title", "Своя папка радио-мода (для станций, которых нет в программе)",
            "Your own radio mod folder (for stations the app does not have)"),
        Row("hint.mod.more", "Папка с файлами .at3", "A folder with .at3 files"),
        Row("hint.mod.optional", "Не обязательна: нужна только для станций мода, которых нет в программе",
            "Optional: needed only for mod stations the app does not have"),
        Row("note.mod.wins",
            "Файл из своей папки берётся вместо встроенного, если в ней есть станция с тем же именем.",
            "A file from your own folder is taken instead of the built-in one when the folder has a station of "
            + "the same name."),
        Row("more.dsp.title", "Звуковая прошивка dspfirm.cdc с вашей консоли",
            "The sound firmware dspfirm.cdc from your console"),
        Row("hint.dsp", "Обычно не нужна: она уже лежит на SD-карте (3ds/dspfirm.cdc)",
            "Usually not needed: it is already on the SD card (3ds/dspfirm.cdc)"),
        Row("note.dsp",
            "Если на карте её нет: меню Luma (L + вниз + Select) -> Miscellaneous options -> Dump DSP firmware.",
            "If the card does not have it: Luma menu (L + Down + Select) -> Miscellaneous options -> Dump DSP "
            + "firmware."),

        // ---------------------------------------------------------------- the build
        Row("btn.stop", "Остановить", "Stop"),
        Row("btn.build", "Собрать", "Build"),
        Row("ready", "Всё готово к сборке.", "Everything is ready for the build."),
        Row("note.allow", "Если macOS спросит разрешение на доступ к папке - нажмите «Разрешить».",
            "If macOS asks for permission to access a folder - click “Allow”."),
        Row("log", "Журнал", "Log"),
        Row("wait.rom", "Выберите файл игры.", "Choose the game file."),
        Row("wait.music", "Уберите образ PSP и станции: в программе нет {0}.",
            "Remove the PSP image and the stations: the app has no {0}."),
        Row("wait.space", "Не хватает места на диске.", "Not enough disk space."),
        Row("wait.checking", "Проверяю файлы...", "Checking the files..."),
        Row("phase.starting", "Запускаю сборку...", "Starting the build..."),
        Row("phase.done", "Готово", "Done"),
        Row("phase.error", "Ошибка", "Error"),
        Row("phase.stopped", "Сборка остановлена.", "The build was stopped."),
        Row("phase.cancelling", "Останавливаю сборку и удаляю временные файлы...",
            "Stopping the build and deleting the temporary files..."),
        Row("log.error", "ОШИБКА: {0}", "ERROR: {0}"),
        Row("err.start", "Не удалось запустить сборщик: {0}", "The builder could not be started: {0}"),
        Row("err.exit", "Сборщик неожиданно завершился (код {0}). Подробности - в журнале.",
            "The builder ended unexpectedly (code {0}). Details are in the log."),
        Row("done.title", "Готово! {0} - {1}", "Done! {0} - {1}"),
        Row("done.stations", "Станции: {0}", "Stations: {0}"),
        Row("btn.finder", "Показать в Finder", "Show in Finder"),
        Row("btn.memo", "Открыть памятку", "Open the notes"),
        Row("done.important", "Важно:", "Important:"),
        Row("done.private", "Файл сделан из вашей копии игры: никому не передавайте и не выкладывайте.",
            "The file is made from your copy of the game: do not give it to anyone and do not upload it."),
        Row("fail.title", "Сборка не получилась", "The build failed"),
        Row("fail.temp", "Временные файлы удалены.", "The temporary files are deleted."),
        Row("cancelled", "Сборка остановлена. Временные файлы удалены.",
            "The build was stopped. The temporary files are deleted."),

        // ---------------------------------------------------------------- alerts, panels
        Row("clt.title", "Нужны инструменты Apple для разработчиков", "Apple's developer tools are needed"),
        Row("clt.text",
            "Сборщику нужен Python, а на этом Mac он появляется вместе с «инструментами командной строки» "
            + "(Command Line Tools) от Apple. Нажмите «Установить», в окне Apple подтвердите установку и дождитесь её "
            + "конца (нужно 1-2 ГБ места и интернет). Потом нажмите в окне сборщика «Проверить снова».",
            "The builder needs Python, and on this Mac it comes with Apple's Command Line Tools. Click “Install”, "
            + "confirm the installation in Apple's window and wait until it ends (it takes 1-2 GB of space and an "
            + "internet connection). Then click “Check again” in the builder's window."),
        Row("clt.install", "Установить", "Install"),
        Row("clt.later", "Не сейчас", "Not now"),
        Row("quit.title", "Идёт сборка", "A build is running"),
        Row("quit.text", "Остановить сборку и выйти? Временные файлы будут удалены, готового файла не будет.",
            "Stop the build and quit? The temporary files will be deleted and there will be no finished file."),
        Row("quit.stop", "Остановить и выйти", "Stop and quit"),
        Row("quit.continue", "Продолжить сборку", "Continue the build"),
        Row("panel.prompt", "Выбрать", "Choose"),
        Row("panel.nds", "Файл игры GTA Chinatown Wars для Nintendo DS (.nds или .zip)",
            "The GTA Chinatown Wars game file for Nintendo DS (.nds or .zip)"),
        Row("panel.iso", "Образ PSP-версии GTA Chinatown Wars (.iso или .cso)",
            "The image of the PSP version of GTA Chinatown Wars (.iso or .cso)"),
        Row("panel.dsp", "Файл dspfirm.cdc с SD-карты вашей консоли (папка 3ds)",
            "The dspfirm.cdc file from your console's SD card (the 3ds folder)"),
        Row("panel.mod", "Папка радио-мода (в ней лежат файлы .at3)", "The radio mod folder (it holds the .at3 files)"),
        Row("panel.out", "Папка, куда положить готовую игру (.cia)", "The folder for the finished game (.cia)"),

        // ---------------------------------------------------------------- menu, About (about.pub.*: the public
        // app's text - nothing private is inside it, so only the result is called private)
        Row("menu.about", "О программе CTW Builder", "About CTW Builder"),
        Row("about.version", "версия {0}", "version {0}"),
        Row("about.intro",
            "Сборщик порта GTA Chinatown Wars (Nintendo DS) для New 3DS. Делает файл .cia из вашей копии игры; всё "
            + "делается на этом Mac, в интернет ничего не отправляется.",
            "A builder of the GTA Chinatown Wars (Nintendo DS) port for the New 3DS. It makes a .cia file from your "
            + "copy of the game; everything is done on this Mac, nothing is sent to the internet."),
        Row("about.pub.nogame", "Игры, её данных и музыки в программе нет.",
            "The app holds no game, no game data and no music."),
        Row("about.pub.nogame.stations", "Игры и её данных в программе нет.",
            "The app holds no game and no game data."),
        Row("about.pub.result",
            "Готовый файл .cia сделан из вашей копии игры: он только для "
            + "личного использования, не выкладывайте и не передавайте его.",
            "The finished .cia file is made from your copy of the game: it is for personal use only, do not "
            + "upload it and do not give it to anyone."),
        Row("about.pub.tools",
            "Чужие программы внутри: makerom (Project_CTR, MIT), bannertool (Steveice10, MIT), ffmpeg (FFmpeg, LGPL), "
            + "Python (Python Software Foundation, PSF). Значок нарисован для этой программы.",
            "Third-party programs inside: makerom (Project_CTR, MIT), bannertool (Steveice10, MIT), ffmpeg (FFmpeg, "
            + "LGPL), Python (Python Software Foundation, PSF). The icon was drawn for this app."),
        Row("about.pub.licenses", "Тексты лицензий: внутри программы, папка Contents/Resources/licenses.",
            "The licence texts: inside the app, folder Contents/Resources/licenses."),
        Row("about.pub.copyright",
            "Сборщик порта GTA Chinatown Wars для New 3DS. Готовый файл .cia - только для личного использования.",
            "A builder of the GTA Chinatown Wars port for the New 3DS. The finished .cia file is for personal use "
            + "only."),
        Row("about.stations",
            "Сторонняя музыка внутри: семь радиостанций фанатского радио-мода (станции GTA IV "
            + "и EFLC), без изменений - папка Contents/Resources/stations. Страница мода: {0}",
            "Third-party music inside: seven radio stations of a fan-made radio mod (GTA IV and EFLC stations), "
            + "unchanged - folder Contents/Resources/stations. The mod's page: {0}"),
        Row("about.priv.private",
            "Только для личного использования. Программу и всё, что она делает, не выкладывайте и не передавайте: "
            + "внутри чужая музыка радио-мода, файл rom_delta.bin (сделан из данных игры) и чужие программы.",
            "For personal use only. Do not upload or give away the app or anything it makes: it holds the radio "
            + "mod's third-party music, the file rom_delta.bin (made from the game's data) and third-party programs."),
        Row("about.priv.tools",
            "Чужие программы внутри: makerom (Project_CTR, MIT), bannertool (Steveice10, MIT), ffmpeg (FFmpeg, GPL). "
            + "Музыка станций - файлы радио-мода GTA IV, без изменений. Значок нарисован для этой программы.",
            "Third-party programs inside: makerom (Project_CTR, MIT), bannertool (Steveice10, MIT), ffmpeg (FFmpeg, "
            + "GPL). The stations' music is the GTA IV radio mod's files, unchanged. The icon was drawn for this app."),
        Row("about.priv.copyright", "Только для личного использования. Не выкладывать и не передавать.",
            "For personal use only. Not to be uploaded or given away."),
    ]
}
