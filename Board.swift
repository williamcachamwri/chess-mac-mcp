import AppKit
import ApplicationServices
import Foundation

// MARK: - Helpers

func fail(_ message: String) -> Never {
    FileHandle.standardError.write(Data((message + "\n").utf8))
    exit(1)
}

func emitJSON(_ object: Any) -> Never {
    do {
        let data = try JSONSerialization.data(withJSONObject: object, options: [.sortedKeys])
        if let text = String(data: data, encoding: .utf8) {
            print(text)
            exit(0)
        }
        fail("Failed to encode JSON output")
    } catch {
        fail("JSON serialization error: \(error)")
    }
}

func attr(_ obj: AXUIElement, _ name: String) -> CFTypeRef? {
    var value: CFTypeRef?
    guard AXUIElementCopyAttributeValue(obj, name as CFString, &value) == .success else { return nil }
    return value
}

func strAttr(_ obj: AXUIElement, _ name: String) -> String {
    (attr(obj, name) as? String) ?? ""
}

func boolAttr(_ obj: AXUIElement, _ name: String) -> Bool? {
    if let b = attr(obj, name) as? Bool { return b }
    if let n = attr(obj, name) as? NSNumber { return n.boolValue }
    return nil
}

func intAttr(_ obj: AXUIElement, _ name: String) -> Int? {
    if let n = attr(obj, name) as? NSNumber { return n.intValue }
    return nil
}

func children(_ obj: AXUIElement) -> [AXUIElement] {
    attr(obj, "AXChildren") as? [AXUIElement] ?? []
}

func press(_ obj: AXUIElement) -> Bool {
    AXUIElementPerformAction(obj, kAXPressAction as CFString) == .success
}

func setAttr(_ obj: AXUIElement, _ name: String, _ value: CFTypeRef) -> Bool {
    AXUIElementSetAttributeValue(obj, name as CFString, value) == .success
}

func findFirst(_ root: AXUIElement, maxDepth: Int = 10, _ pred: (AXUIElement) -> Bool) -> AXUIElement? {
    if pred(root) { return root }
    if maxDepth <= 0 { return nil }
    for c in children(root) {
        if let hit = findFirst(c, maxDepth: maxDepth - 1, pred) { return hit }
    }
    return nil
}

func findAll(_ root: AXUIElement, maxDepth: Int = 10, _ pred: (AXUIElement) -> Bool) -> [AXUIElement] {
    var result = [AXUIElement]()
    func walk(_ el: AXUIElement, _ depth: Int) {
        if pred(el) { result.append(el) }
        if depth <= 0 { return }
        for c in children(el) { walk(c, depth - 1) }
    }
    walk(root, maxDepth)
    return result
}

func findById(_ root: AXUIElement, _ id: String, maxDepth: Int = 10) -> AXUIElement? {
    findFirst(root, maxDepth: maxDepth) { strAttr($0, "AXIdentifier") == id }
}

func postUnicodeKey(_ ch: Character, pid: pid_t) -> Bool {
    guard var unit = String(ch).utf16.first else { return false }
    for down in [true, false] {
        guard let ev = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: down) else { return false }
        ev.keyboardSetUnicodeString(stringLength: 1, unicodeString: &unit)
        ev.postToPid(pid)
    }
    return true
}

func postKeyChord(keyCode: CGKeyCode, flags: CGEventFlags, pid: pid_t) -> Bool {
    for down in [true, false] {
        guard let ev = CGEvent(keyboardEventSource: nil, virtualKey: keyCode, keyDown: down) else { return false }
        ev.flags = flags
        ev.postToPid(pid)
    }
    return true
}

// MARK: - Localization Tables (Chess.app .loctable)

struct LocaleTables {
    var pieceNameToSymbol: [String: String] = [:]
    var whiteMovePhrases: Set<String> = ["white to move", "bên trắng đi"]
    var blackMovePhrases: Set<String> = ["black to move", "bên đen đi"]
    var whiteWinPhrases: Set<String> = ["white wins!", "bên trắng thắng!"]
    var blackWinPhrases: Set<String> = ["black wins!", "bên đen thắng!"]
    var drawPhrases: Set<String> = ["draw!", "hòa!"]
    var styleLocalizedToCanonical: [String: String] = [:]
    var styleCanonicalToLocalized: [String: Set<String>] = [:]
    var menuTitles: [String: Set<String>] = [:]
    var buttonPhrases: [String: Set<String>] = [
        "accept": ["accept", "chấp nhận", "allow", "cho phép"],
        "allow": ["allow", "cho phép", "accept", "chấp nhận"],
        "refuse": ["refuse", "từ chối", "decline"],
        "ok": ["ok"],
        "cancel": ["cancel", "hủy"],
        "start": ["start", "bắt đầu", "play now", "chơi ngay"],
    ]

    init() {
        let res = URL(fileURLWithPath: "/System/Applications/Chess.app/Contents/Resources")
        loadLocalizable(res.appendingPathComponent("Localizable.loctable"))
        loadMainMenu(res.appendingPathComponent("MainMenu.loctable"))
        loadBoard(res.appendingPathComponent("Board.loctable"))
    }

    private func loadPlist(_ url: URL) -> [String: Any]? {
        guard let data = try? Data(contentsOf: url),
              let raw = try? PropertyListSerialization.propertyList(from: data, format: nil),
              let dict = raw as? [String: Any] else { return nil }
        return dict
    }

    private mutating func loadLocalizable(_ url: URL) {
        guard let root = loadPlist(url) else { return }
        let pieceKeys: [(String, String)] = [
            ("white_king", "K"), ("white_queen", "Q"), ("white_rook", "R"),
            ("white_bishop", "B"), ("white_knight", "N"), ("white_pawn", "P"),
            ("black_king", "k"), ("black_queen", "q"), ("black_rook", "r"),
            ("black_bishop", "b"), ("black_knight", "n"), ("black_pawn", "p"),
        ]
        let styles = ["Wood", "Marble", "Metal", "Grass", "Fur"]
        for s in styles {
            styleLocalizedToCanonical[s.lowercased()] = s
            styleCanonicalToLocalized[s, default: []].insert(s.lowercased())
        }
        for (_, val) in root {
            guard let loc = val as? [String: String] else { continue }
            for (k, sym) in pieceKeys {
                if let name = loc[k]?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased(), !name.isEmpty {
                    pieceNameToSymbol[name] = sym
                }
            }
            if let s = loc["white_move_msg"]?.lowercased() { whiteMovePhrases.insert(s) }
            if let s = loc["black_move_msg"]?.lowercased() { blackMovePhrases.insert(s) }
            if let s = loc["white_win_msg"]?.lowercased() { whiteWinPhrases.insert(s) }
            if let s = loc["black_win_msg"]?.lowercased() { blackWinPhrases.insert(s) }
            if let s = loc["draw_msg"]?.lowercased() { drawPhrases.insert(s) }
            for style in styles {
                if let l = loc[style]?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased(), !l.isEmpty {
                    styleLocalizedToCanonical[l] = style
                    styleCanonicalToLocalized[style, default: []].insert(l)
                }
            }
            if let s = loc["draw_request_yes"]?.lowercased() { buttonPhrases["accept", default: []].insert(s) }
            if let s = loc["draw_request_no"]?.lowercased() { buttonPhrases["refuse", default: []].insert(s) }
            if let s = loc["takeback_request_yes"]?.lowercased() { buttonPhrases["allow", default: []].insert(s) }
            if let s = loc["takeback_request_no"]?.lowercased() { buttonPhrases["refuse", default: []].insert(s) }
            if let s = loc["menu_item_record_game"]?.lowercased() { menuTitles["record_game", default: []].insert(s) }
            if let s = loc["menu_item_stop_recording"]?.lowercased() { menuTitles["stop_recording", default: []].insert(s) }
        }
    }

    private mutating func loadMainMenu(_ url: URL) {
        guard let root = loadPlist(url) else { return }
        let keyMap: [(String, String)] = [
            ("395.title", "takeback"),
            ("200906.title", "resign"),
            ("200907.title", "offer_draw"),
            ("397.title", "show_hint"),
            ("398.title", "show_last_move"),
            ("200501.title", "game_log"),
            ("200922.title", "achievements"),
            ("Ock-lK-K4z.title", "edge_notation"),
            ("82.title", "new_game"),
            ("402.title", "open"),
            ("653.title", "save"),
            ("701.title", "save_as"),
            ("200732.title", "close"),
            ("129.title", "preferences"),
            ("sj3-Ji-hQ4.title", "shareplay"),
            ("200920.title", "fullscreen"),
        ]
        for (_, val) in root {
            guard let loc = val as? [String: String] else { continue }
            for (k, canon) in keyMap {
                if let t = loc[k]?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased(), !t.isEmpty {
                    menuTitles[canon, default: []].insert(t)
                }
            }
        }
        menuTitles["takeback", default: []].formUnion(["take back", "đi lại"])
        menuTitles["resign", default: []].formUnion(["resign", "đầu hàng"])
        menuTitles["offer_draw", default: []].formUnion(["offer draw", "đề nghị hòa"])
        menuTitles["show_hint", default: []].formUnion(["show hint", "hiển thị gợi ý"])
        menuTitles["show_last_move", default: []].formUnion(["show last move", "hiển thị lượt đi sau cùng"])
        menuTitles["game_log", default: []].formUnion(["game log", "bản ghi trò chơi"])
        menuTitles["achievements", default: []].formUnion(["achievements", "thành tích"])
        menuTitles["edge_notation", default: []].formUnion(["edge notation", "ghi chú cạnh"])
        menuTitles["preferences", default: []].formUnion(["settings…", "preferences…", "cài đặt…", "tùy chọn…"])
        menuTitles["shareplay", default: []].formUnion(["new shareplay session", "phiên shareplay mới"])
    }

    private mutating func loadBoard(_ url: URL) {
        guard let root = loadPlist(url) else { return }
        for (_, val) in root {
            guard let loc = val as? [String: String] else { continue }
            if let s = loc["201770.title"]?.lowercased() { buttonPhrases["start", default: []].insert(s) }
            if let s = loc["201769.title"]?.lowercased() { buttonPhrases["cancel", default: []].insert(s) }
            if let s = loc["200815.title"]?.lowercased() { buttonPhrases["ok", default: []].insert(s) }
            if let s = loc["200816.title"]?.lowercased() { buttonPhrases["cancel", default: []].insert(s) }
        }
    }

    func decodeSquare(_ rawDesc: String) -> (square: String, piece: String?)? {
        let trimmed = rawDesc.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard trimmed.count >= 2 else { return nil }
        let sq = String(trimmed.suffix(2))
        guard sq.range(of: "^[a-h][1-8]$", options: .regularExpression) != nil else { return nil }
        if trimmed == sq { return (sq, nil) }
        var piecePart = String(trimmed.dropLast(2))
        piecePart = piecePart.trimmingCharacters(in: CharacterSet.whitespacesAndNewlines.union(CharacterSet(charactersIn: ",:-")))
        if let sym = pieceNameToSymbol[piecePart] {
            return (sq, sym)
        }
        // Fallback substring match for compound descriptions
        for (name, sym) in pieceNameToSymbol {
            if piecePart == name || piecePart.contains(name) {
                return (sq, sym)
            }
        }
        return (sq, "?")
    }

    func inferTurnAndOutcome(title: String) -> (turn: String?, outcome: String?) {
        let low = title.lowercased()
        var turn: String? = nil
        var outcome: String? = nil
        for p in whiteWinPhrases where low.contains(p) { outcome = "1-0"; break }
        if outcome == nil {
            for p in blackWinPhrases where low.contains(p) { outcome = "0-1"; break }
        }
        if outcome == nil {
            for p in drawPhrases where low.contains(p) { outcome = "1/2-1/2"; break }
        }
        if outcome == nil {
            for p in whiteMovePhrases where low.contains(p) { turn = "white"; break }
            if turn == nil {
                for p in blackMovePhrases where low.contains(p) { turn = "black"; break }
            }
        }
        return (turn, outcome)
    }

    func canonicalStyle(_ raw: String) -> String {
        let low = raw.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return styleLocalizedToCanonical[low] ?? raw
    }

    func matchesStyle(_ itemTitle: String, target: String) -> Bool {
        let low = itemTitle.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let canon = canonicalStyle(target)
        if low == canon.lowercased() || low == target.lowercased() { return true }
        return styleCanonicalToLocalized[canon]?.contains(low) ?? false
    }
}

let L = LocaleTables()

// MARK: - Chess Application & Window Helpers

func runningChess() -> NSRunningApplication? {
    NSRunningApplication.runningApplications(withBundleIdentifier: "com.apple.Chess")
        .first(where: { $0.bundleURL?.path == "/System/Applications/Chess.app" })
        ?? NSRunningApplication.runningApplications(withBundleIdentifier: "com.apple.Chess").first
}

func ensureChessRunning(launchIfNeeded: Bool) -> NSRunningApplication {
    if let app = runningChess() { return app }
    if !launchIfNeeded { fail("Chess.app is not running") }
    let proc = Process()
    proc.executableURL = URL(fileURLWithPath: "/usr/bin/open")
    proc.arguments = ["-a", "/System/Applications/Chess.app"]
    try? proc.run()
    proc.waitUntilExit()
    for _ in 0..<30 {
        if let app = runningChess() {
            usleep(400_000)
            return app
        }
        usleep(150_000)
    }
    fail("Failed to launch Chess.app")
}

func activateChess(_ chess: NSRunningApplication) {
    chess.activate(options: [])
    usleep(200_000)
}

func docPath(of window: AXUIElement) -> String {
    let raw = strAttr(window, "AXDocument")
    if let u = URL(string: raw), u.isFileURL {
        return u.resolvingSymlinksInPath().path
    }
    return raw
}

func findBoardGroup(in window: AXUIElement) -> (AXUIElement, [AXUIElement])? {
    for group in children(window) {
        let cells = children(group)
        if cells.count == 64 {
            return (group, cells)
        }
    }
    return nil
}

func sheetInfo(of window: AXUIElement) -> [String: Any]? {
    guard let sheet = findFirst(window, maxDepth: 2, { strAttr($0, "AXRole") == "AXSheet" }) else { return nil }
    let id = strAttr(sheet, "AXIdentifier")
    let texts = findAll(sheet, maxDepth: 6) { strAttr($0, "AXRole") == "AXStaticText" }
        .map { (strAttr($0, "AXValue").isEmpty ? strAttr($0, "AXTitle") : strAttr($0, "AXValue")) }
        .filter { !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
    let buttons = findAll(sheet, maxDepth: 6) { strAttr($0, "AXRole") == "AXButton" }
        .map { btn -> [String: Any] in
            [
                "title": strAttr(btn, "AXTitle"),
                "id": strAttr(btn, "AXIdentifier"),
                "enabled": boolAttr(btn, "AXEnabled") ?? true,
            ]
        }
    var kind = "unknown"
    if id == "_NS:790" { kind = "preferences" }
    else if id == "_NS:638" { kind = "game_info" }
    else if findById(sheet, "_NS:398") != nil || findById(sheet, "_NS:435") != nil { kind = "new_game" }
    else {
        let joined = texts.joined(separator: " ").lowercased()
        if joined.contains("game center") || joined.contains("match") || joined.contains("ghép") {
            kind = "game_center"
        } else if joined.contains("draw") || joined.contains("hòa") {
            kind = "draw_offer"
        } else if joined.contains("take back") || joined.contains("đi lại") {
            kind = "takeback_offer"
        } else if !buttons.isEmpty {
            kind = "dialog"
        }
    }
    return [
        "id": id,
        "kind": kind,
        "texts": texts,
        "buttons": buttons,
    ]
}

func sheetValue(of window: AXUIElement) -> Any {
    if let s = sheetInfo(of: window) { return s }
    return NSNull()
}

func isGameLogVisible(in window: AXUIElement) -> Bool {
    if findById(window, "_NS:90", maxDepth: 6) != nil { return true }
    if findById(window, "_NS:82", maxDepth: 5) != nil { return true }
    return false
}

func windowSummary(_ win: AXUIElement, index: Int, focusedWindow: AXUIElement?) -> [String: Any] {
    let title = strAttr(win, "AXTitle")
    let doc = docPath(of: win)
    let minimized = boolAttr(win, "AXMinimized") ?? false
    let focused = focusedWindow.map { CFEqual($0, win) } ?? false
    let (turnHint, outcomeHint) = L.inferTurnAndOutcome(title: title)
    let sheet = sheetInfo(of: win)
    let hasBoard = findBoardGroup(in: win) != nil
    let isLocalFile = !doc.isEmpty
    // Game Center matches have empty AXDocument and title containing " | " with opponent names (not default "Computer"/"Máy tính")
    let isGameCenter: Bool = {
        if isLocalFile { return false }
        if sheet?["kind"] as? String == "game_center" { return true }
        if title.contains(" | ") && title.contains(" - ") {
            let low = title.lowercased()
            if !low.contains(" - computer") && !low.contains("computer - ")
                && !low.contains(" - máy tính") && !low.contains("máy tính - ") {
                return true
            }
        }
        return false
    }()
    var out: [String: Any] = [
        "index": index,
        "title": title,
        "document": doc,
        "is_local_file": isLocalFile,
        "is_game_center": isGameCenter,
        "focused": focused,
        "minimized": minimized,
        "has_sheet": sheet != nil,
        "game_log_visible": isGameLogVisible(in: win),
        "squares_count": hasBoard ? 64 : 0,
    ]
    out["turn_hint"] = turnHint ?? NSNull()
    out["outcome_hint"] = outcomeHint ?? NSNull()
    out["sheet"] = sheet ?? NSNull()
    return out
}

struct WindowSelector {
    var index: Int?
    var titleSubstr: String?
    var docPath: String?
}

func selectWindow(app: AXUIElement, selector: WindowSelector, allowSingleDefault: Bool = true) -> (AXUIElement, Int) {
    let wins = attr(app, "AXWindows") as? [AXUIElement] ?? []
    guard !wins.isEmpty else { fail("No Chess.app windows are open") }

    if let doc = selector.docPath, !doc.isEmpty {
        let target = URL(fileURLWithPath: doc).resolvingSymlinksInPath().path
        let matches = wins.enumerated().filter { (_, w) in docPath(of: w) == target }
        guard matches.count == 1 else {
            fail("Cannot uniquely identify Chess window for document: \(target) (matches: \(matches.count))")
        }
        return (matches[0].element, matches[0].offset)
    }

    if let titleSub = selector.titleSubstr, !titleSub.isEmpty {
        let low = titleSub.lowercased()
        let matches = wins.enumerated().filter { (_, w) in strAttr(w, "AXTitle").lowercased().contains(low) }
        guard matches.count == 1 else {
            let list = wins.enumerated().map { "[\($0.offset)] \(strAttr($0.element, "AXTitle"))" }.joined(separator: "; ")
            fail("Title filter '\(titleSub)' matched \(matches.count) windows. Open windows: \(list)")
        }
        return (matches[0].element, matches[0].offset)
    }

    if let idx = selector.index {
        guard idx >= 0 && idx < wins.count else {
            fail("window_index \(idx) out of range (0..<\(wins.count))")
        }
        return (wins[idx], idx)
    }

    if wins.count == 1 && allowSingleDefault {
        return (wins[0], 0)
    }

    if allowSingleDefault {
        let list = wins.enumerated().map { "[\($0.offset)] \(strAttr($0.element, "AXTitle"))" }.joined(separator: "; ")
        fail("Ambiguous target: \(wins.count) Chess.app windows are open; pass window_index, window_title, or document_path. Open windows: \(list)")
    }
    return (wins[0], 0)
}

func focusWindow(_ win: AXUIElement, chess: NSRunningApplication) {
    if boolAttr(win, "AXMinimized") == true {
        _ = setAttr(win, "AXMinimized", kCFBooleanFalse)
        usleep(200_000)
    }
    activateChess(chess)
    _ = AXUIElementPerformAction(win, kAXRaiseAction as CFString)
    _ = setAttr(win, "AXMain", kCFBooleanTrue)
    usleep(200_000)
}

// MARK: - Menu Discovery & Execution

struct MenuSpec {
    let ids: [String]
    let cmdChar: String?
    let cmdMod: Int?
    let titleKey: String
    let menuBarIndex: Int?
}

let MENU_SPECS: [String: MenuSpec] = [
    "preferences": MenuSpec(ids: ["_NS:70"], cmdChar: ",", cmdMod: 0, titleKey: "preferences", menuBarIndex: 1),
    "new_game": MenuSpec(ids: ["_NS:56"], cmdChar: "n", cmdMod: 0, titleKey: "new_game", menuBarIndex: 2),
    "shareplay": MenuSpec(ids: ["_NS:18"], cmdChar: nil, cmdMod: nil, titleKey: "shareplay", menuBarIndex: 2),
    "open": MenuSpec(ids: ["_NS:124"], cmdChar: "o", cmdMod: 0, titleKey: "open", menuBarIndex: 2),
    "close": MenuSpec(ids: ["_NS:218", "_NS:164"], cmdChar: "w", cmdMod: 0, titleKey: "close", menuBarIndex: 2),
    "save": MenuSpec(ids: ["_NS:143"], cmdChar: "s", cmdMod: 0, titleKey: "save", menuBarIndex: 2),
    "save_as": MenuSpec(ids: ["_NS:150"], cmdChar: "S", cmdMod: 1, titleKey: "save_as", menuBarIndex: 2),
    "edge_notation": MenuSpec(ids: ["_NS:261"], cmdChar: nil, cmdMod: nil, titleKey: "edge_notation", menuBarIndex: 4),
    "takeback": MenuSpec(ids: ["_NS:103"], cmdChar: "z", cmdMod: 0, titleKey: "takeback", menuBarIndex: 5),
    "resign": MenuSpec(ids: ["_NS:222"], cmdChar: nil, cmdMod: nil, titleKey: "resign", menuBarIndex: 5),
    "offer_draw": MenuSpec(ids: [], cmdChar: nil, cmdMod: nil, titleKey: "offer_draw", menuBarIndex: 5),
    "show_hint": MenuSpec(ids: ["_NS:110"], cmdChar: "]", cmdMod: 0, titleKey: "show_hint", menuBarIndex: 5),
    "show_last_move": MenuSpec(ids: ["_NS:117"], cmdChar: "[", cmdMod: 0, titleKey: "show_last_move", menuBarIndex: 5),
    "game_log": MenuSpec(ids: ["_NS:157"], cmdChar: "l", cmdMod: 0, titleKey: "game_log", menuBarIndex: 5),
    "achievements": MenuSpec(ids: ["_NS:235"], cmdChar: nil, cmdMod: nil, titleKey: "achievements", menuBarIndex: 5),
    "fullscreen": MenuSpec(ids: ["_NS:228"], cmdChar: "F", cmdMod: 24, titleKey: "fullscreen", menuBarIndex: 6),
]

func menuRootFor(_ mb: AXUIElement, menuBarIndex: Int?) -> AXUIElement {
    let items = children(mb)
    if let idx = menuBarIndex, idx >= 0 && idx < items.count {
        return items[idx]
    }
    return mb
}

func findMenuItem(app: AXUIElement, actionName: String, openBarIfEmpty: Bool = false) -> AXUIElement? {
    guard let mb = attr(app, "AXMenuBar") as! AXUIElement?,
          let spec = MENU_SPECS[actionName] else { return nil }
    let root = menuRootFor(mb, menuBarIndex: spec.menuBarIndex)
    func search(in el: AXUIElement) -> AXUIElement? {
        for id in spec.ids {
            if let hit = findById(el, id, maxDepth: 4) { return hit }
        }
        let titles = L.menuTitles[spec.titleKey] ?? []
        if !titles.isEmpty {
            if let hit = findFirst(el, maxDepth: 4, {
                strAttr($0, "AXRole") == "AXMenuItem" && titles.contains(strAttr($0, "AXTitle").trimmingCharacters(in: .whitespacesAndNewlines).lowercased())
            }) {
                return hit
            }
        }
        if let ch = spec.cmdChar {
            if let hit = findFirst(el, maxDepth: 4, {
                guard strAttr($0, "AXRole") == "AXMenuItem" else { return false }
                let itemCh = strAttr($0, "AXMenuItemCmdChar")
                let itemMod = intAttr($0, "AXMenuItemCmdModifiers") ?? 0
                if let expectedMod = spec.cmdMod {
                    return itemCh.lowercased() == ch.lowercased() && itemMod == expectedMod
                }
                return itemCh.lowercased() == ch.lowercased()
            }) {
                return hit
            }
        }
        return nil
    }

    if let hit = search(in: root) { return hit }
    if openBarIfEmpty {
        _ = press(root)
        usleep(220_000)
        let hit = search(in: root)
        if hit == nil {
            _ = AXUIElementPerformAction(root, kAXCancelAction as CFString)
        }
        return hit
    }
    return search(in: mb)
}

func menuStatesSnapshot(app: AXUIElement) -> [String: [String: Any]] {
    let keys = ["takeback", "resign", "offer_draw", "show_hint", "show_last_move", "game_log", "edge_notation", "achievements", "preferences", "fullscreen"]
    var result = [String: [String: Any]]()
    for k in keys {
        if let item = findMenuItem(app: app, actionName: k, openBarIfEmpty: false) {
            let enabled = boolAttr(item, "AXEnabled") ?? false
            let mark = strAttr(item, "AXMenuItemMarkChar")
            result[k] = [
                "present": true,
                "enabled": enabled,
                "checked": !mark.isEmpty,
                "title": strAttr(item, "AXTitle"),
            ]
        } else {
            result[k] = ["present": false, "enabled": false, "checked": false, "title": ""]
        }
    }
    return result
}

func waitForSheetDismissed(_ win: AXUIElement, maxSteps: Int = 20) {
    for _ in 0..<maxSteps {
        if findFirst(win, maxDepth: 2, { strAttr($0, "AXRole") == "AXSheet" }) == nil {
            usleep(120_000)
            return
        }
        usleep(100_000)
    }
}

func pressMenuItem(app: AXUIElement, actionName: String) -> String {
    var item = findMenuItem(app: app, actionName: actionName, openBarIfEmpty: false)
    if item == nil || boolAttr(item!, "AXEnabled") == false {
        // Opening the top-level menu forces AppKit menuWillOpen / validateMenuItem refresh.
        if let mb = attr(app, "AXMenuBar") as! AXUIElement?, let spec = MENU_SPECS[actionName] {
            let root = menuRootFor(mb, menuBarIndex: spec.menuBarIndex)
            _ = press(root)
            usleep(220_000)
            item = findMenuItem(app: app, actionName: actionName, openBarIfEmpty: false)
            if item == nil || boolAttr(item!, "AXEnabled") == false {
                _ = AXUIElementPerformAction(root, kAXCancelAction as CFString)
            }
        }
    }
    guard let target = item else {
        fail("Menu item '\(actionName)' is not available for the current window")
    }
    let title = strAttr(target, "AXTitle")
    if boolAttr(target, "AXEnabled") == false {
        fail("Menu item '\(actionName)' (\(title)) is currently disabled")
    }
    guard press(target) else {
        fail("Failed to press menu item '\(actionName)' (\(title))")
    }
    return title
}

// MARK: - Board Reading & Moves

func readSquares(of window: AXUIElement) -> (squares: [String: Any], placement: String, occupied: [String], elements: [String: AXUIElement]) {
    guard let (_, cells) = findBoardGroup(in: window) else {
        fail("Could not find 64-square Chess board in window")
    }
    var squaresMap = [String: Any]()
    var pieceMap = [String: String]()
    var occupied = [String]()
    var elements = [String: AXUIElement]()
    for cell in cells {
        let raw = strAttr(cell, "AXDescription").isEmpty ? strAttr(cell, "AXTitle") : strAttr(cell, "AXDescription")
        guard let decoded = L.decodeSquare(raw) else { continue }
        elements[decoded.square] = cell
        if let sym = decoded.piece {
            squaresMap[decoded.square] = sym
            pieceMap[decoded.square] = sym
            occupied.append(decoded.square)
        } else {
            squaresMap[decoded.square] = NSNull()
        }
    }
    guard elements.count == 64 else {
        fail("Expected 64 board squares, decoded \(elements.count)")
    }
    let files = ["a", "b", "c", "d", "e", "f", "g", "h"]
    var rankStrings = [String]()
    for rank in stride(from: 8, through: 1, by: -1) {
        var row = ""
        var empty = 0
        for f in files {
            let key = "\(f)\(rank)"
            if let sym = pieceMap[key] {
                if empty > 0 { row += "\(empty)"; empty = 0 }
                row += sym
            } else {
                empty += 1
            }
        }
        if empty > 0 { row += "\(empty)" }
        rankStrings.append(row)
    }
    return (squaresMap, rankStrings.joined(separator: "/"), occupied.sorted(), elements)
}

func readGameLogEntries(of window: AXUIElement) -> [String] {
    guard let logGroup = findById(window, "_NS:90", maxDepth: 6) else { return [] }
    return children(logGroup).compactMap { el -> String? in
        let t = strAttr(el, "AXTitle")
        let v = strAttr(el, "AXValue")
        let txt = !t.isEmpty ? t : v
        return txt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? nil : txt
    }
}

// MARK: - PopUp / Slider / Checkbox Helpers

func openPopUpMenu(_ popup: AXUIElement) -> AXUIElement? {
    _ = AXUIElementPerformAction(popup, kAXShowMenuAction as CFString)
    usleep(220_000)
    if let menu = findFirst(popup, maxDepth: 3, { strAttr($0, "AXRole") == "AXMenu" }) {
        return menu
    }
    _ = press(popup)
    usleep(220_000)
    return findFirst(popup, maxDepth: 3, { strAttr($0, "AXRole") == "AXMenu" })
}

func selectPopUpIndex(_ popup: AXUIElement, index: Int) -> String {
    guard let menu = openPopUpMenu(popup) else {
        fail("Popup menu did not open")
    }
    let items = children(menu).filter { strAttr($0, "AXRole") == "AXMenuItem" && !strAttr($0, "AXTitle").isEmpty }
    guard index >= 0 && index < items.count else {
        _ = AXUIElementPerformAction(menu, kAXCancelAction as CFString)
        fail("Popup index \(index) out of range (0..<\(items.count))")
    }
    let chosenTitle = strAttr(items[index], "AXTitle")
    guard press(items[index]) else { fail("Failed to select popup item '\(chosenTitle)'") }
    usleep(500_000)
    return chosenTitle
}

func listPopUpItems(_ popup: AXUIElement) -> [String] {
    guard let menu = openPopUpMenu(popup) else { return [] }
    let names = children(menu)
        .filter { strAttr($0, "AXRole") == "AXMenuItem" }
        .map { strAttr($0, "AXTitle") }
        .filter { !$0.isEmpty }
    _ = AXUIElementPerformAction(menu, kAXCancelAction as CFString)
    usleep(150_000)
    return names
}

func selectPopUpMatching(_ popup: AXUIElement, _ matcher: (String) -> Bool, label: String) -> String {
    guard let menu = openPopUpMenu(popup) else {
        fail("Popup menu did not open for \(label)")
    }
    let items = children(menu).filter { strAttr($0, "AXRole") == "AXMenuItem" }
    for item in items {
        let title = strAttr(item, "AXTitle")
        if !title.isEmpty && matcher(title) {
            guard press(item) else { fail("Failed to select '\(title)' for \(label)") }
            usleep(650_000)
            return title
        }
    }
    let available = items.map { strAttr($0, "AXTitle") }.filter { !$0.isEmpty }
    _ = AXUIElementPerformAction(menu, kAXCancelAction as CFString)
    fail("No option matching '\(label)'. Available: \(available.joined(separator: ", "))")
}

func setCheckBox(_ cb: AXUIElement, desired: Bool) {
    let cur = (intAttr(cb, "AXValue") ?? 0) != 0
    if cur != desired {
        _ = press(cb)
        usleep(180_000)
    }
}

func setSlider(_ slider: AXUIElement, value: Int) {
    _ = setAttr(slider, "AXValue", NSNumber(value: value))
    usleep(180_000)
}

func setTextField(_ field: AXUIElement, value: String) {
    _ = setAttr(field, "AXFocused", kCFBooleanTrue)
    _ = setAttr(field, "AXValue", value as CFString)
    usleep(100_000)
}

// MARK: - CLI Flag Parser

func parseFlags(_ args: [String]) -> [String: String] {
    var map = [String: String]()
    var i = 0
    while i < args.count {
        let a = args[i]
        if a.hasPrefix("--") {
            let key = String(a.dropFirst(2))
            if i + 1 < args.count && !args[i + 1].hasPrefix("--") {
                map[key] = args[i + 1]
                i += 2
            } else {
                map[key] = "true"
                i += 1
            }
        } else {
            i += 1
        }
    }
    return map
}

func parseSelector(_ flags: [String: String]) -> WindowSelector {
    WindowSelector(
        index: flags["index"].flatMap { Int($0) },
        titleSubstr: flags["title"],
        docPath: flags["doc"]
    )
}

// MARK: - Legacy Entry Points

let args = CommandLine.arguments
guard AXIsProcessTrusted() else {
    fail("macOS Accessibility unavailable. Allow the MCP host or Board in Privacy & Security > Accessibility, then restart the client. Direct mode works without it.")
}

if args.count == 2 && args[1] == "check" {
    print("ready")
    exit(0)
}

// Legacy 3-argument signature: Board <path.game> <occupied_csv> <uci>
if args.count == 4 && !args[1].hasPrefix("-") && args[1].hasSuffix(".game") {
    let path = URL(fileURLWithPath: args[1]).resolvingSymlinksInPath()
    guard path.pathExtension == "game", path.lastPathComponent.hasPrefix("ChessMCP-") else { fail("Wrong game") }
    let move = args[3]
    guard move.range(of: "^[a-h][1-8][a-h][1-8][qrbnk]?$", options: .regularExpression) != nil else { fail("Bad move") }
    let chess = ensureChessRunning(launchIfNeeded: false)
    let app = AXUIElementCreateApplication(chess.processIdentifier)
    let (window, _) = selectWindow(app: app, selector: WindowSelector(docPath: path.path), allowSingleDefault: false)
    let (_, _, occupied, elements) = readSquares(of: window)
    guard occupied.joined(separator: ",") == args[2] else {
        fail("Chess board differs from the saved position. No move sent.")
    }
    let from = String(move.prefix(2)), to = String(move.dropFirst(2).prefix(2))
    if move.count == 5 {
        guard chess.isActive, let front = attr(app, "AXFocusedWindow"), CFEqual(front, window) else {
            fail("Bring this Chess game to the front for promotion")
        }
        for ch in "=" + String(move.suffix(1)) {
            guard postUnicodeKey(ch, pid: chess.processIdentifier) else { fail("Promotion event failed") }
            usleep(90_000)
        }
    }
    for key in [from, to] {
        guard let sq = elements[key], press(sq) else {
            fail("Square press failed. Check the board before trying again.")
        }
        usleep(130_000)
    }
    print(move)
    exit(0)
}

guard args.count >= 2 else {
    fail("Expected subcommand: check | windows | read-board | move | new-game | action | settings | game-info")
}

let subcmd = args[1]
let flags = parseFlags(Array(args.dropFirst(2)))

// MARK: - Subcommands

switch subcmd {
case "windows":
    guard let chess = runningChess() else {
        emitJSON(["running": false, "windows": []])
    }
    let app = AXUIElementCreateApplication(chess.processIdentifier)
    let wins = attr(app, "AXWindows") as? [AXUIElement] ?? []
    let focused = attr(app, "AXFocusedWindow") as! AXUIElement?
    let summaries = wins.enumerated().map { windowSummary($0.element, index: $0.offset, focusedWindow: focused) }
    emitJSON(["running": true, "pid": chess.processIdentifier, "windows": summaries])

case "read-board":
    let chess = ensureChessRunning(launchIfNeeded: false)
    let app = AXUIElementCreateApplication(chess.processIdentifier)
    let sel = parseSelector(flags)
    let (win, idx) = selectWindow(app: app, selector: sel, allowSingleDefault: true)
    let includeLog = flags["include-log"] != "false"
    let tempOpenLog = flags["temp-open-log"] == "true"
    let focusForMenus = flags["focus"] == "true" || tempOpenLog
    if focusForMenus {
        focusWindow(win, chess: chess)
    }
    let logWasVisible = isGameLogVisible(in: win)
    var logEntries = [String]()
    if includeLog {
        if logWasVisible {
            logEntries = readGameLogEntries(of: win)
        } else if tempOpenLog {
            focusWindow(win, chess: chess)
            if let item = findMenuItem(app: app, actionName: "game_log", openBarIfEmpty: false),
               boolAttr(item, "AXEnabled") == true {
                _ = press(item)
                usleep(350_000)
                logEntries = readGameLogEntries(of: win)
                _ = press(item)
                usleep(200_000)
            }
        }
    }
    let (squares, placement, occupied, _) = readSquares(of: win)
    let focused = attr(app, "AXFocusedWindow") as! AXUIElement?
    let summary = windowSummary(win, index: idx, focusedWindow: focused)
    let menus = menuStatesSnapshot(app: app)
    emitJSON([
        "window": summary,
        "squares": squares,
        "board_fen": placement,
        "occupied": occupied,
        "log_moves": logEntries,
        "log_was_visible": logWasVisible,
        "menus": menus,
        "sheet": sheetValue(of: win),
    ])

case "move":
    guard let uci = flags["uci"]?.trimmingCharacters(in: .whitespacesAndNewlines), !uci.isEmpty else {
        fail("Missing --uci <move>")
    }
    if uci.contains("@") {
        fail("DROP_REQUIRES_FILE_RELOAD: Crazyhouse drop move '\(uci)' cannot be pressed via AX because MBCBoardMTLView only exposes the 64 board squares.")
    }
    let lowUci = uci.lowercased()
    guard lowUci.range(of: "^[a-h][1-8][a-h][1-8][qrbnk]?$", options: .regularExpression) != nil else {
        fail("Invalid UCI move: \(uci)")
    }
    let chess = ensureChessRunning(launchIfNeeded: false)
    let app = AXUIElementCreateApplication(chess.processIdentifier)
    let (win, idx) = selectWindow(app: app, selector: parseSelector(flags), allowSingleDefault: true)
    focusWindow(win, chess: chess)

    let (_, placementBefore, occupiedBefore, elements) = readSquares(of: win)
    if let expFen = flags["expected-board-fen"], !expFen.isEmpty, placementBefore != expFen {
        fail("Board position changed before move (expected \(expFen), actual \(placementBefore)). No move sent.")
    }
    if let expOcc = flags["expected-occupied"], !expOcc.isEmpty, occupiedBefore.joined(separator: ",") != expOcc {
        fail("Board occupancy changed before move. No move sent.")
    }

    let from = String(lowUci.prefix(2))
    let to = String(lowUci.dropFirst(2).prefix(2))
    if lowUci.count == 5 {
        let promo = String(lowUci.suffix(1))
        if promo == "k" && flags["variant"] != "suicide" {
            fail("King promotion (=k) is only valid in suicide chess")
        }
        focusWindow(win, chess: chess)
        for ch in "=" + promo {
            guard postUnicodeKey(ch, pid: chess.processIdentifier) else { fail("Failed to send promotion key '\(ch)'") }
            usleep(90_000)
        }
    }
    for key in [from, to] {
        guard let sq = elements[key], press(sq) else {
            fail("Failed to press square \(key)")
        }
        usleep(140_000)
    }
    usleep(350_000)
    if flags["save"] == "true" && !docPath(of: win).isEmpty {
        if let saveItem = findMenuItem(app: app, actionName: "save", openBarIfEmpty: true),
           boolAttr(saveItem, "AXEnabled") == true {
            _ = press(saveItem)
            usleep(250_000)
        }
    }
    let (squaresAfter, placementAfter, _, _) = readSquares(of: win)
    let focused = attr(app, "AXFocusedWindow") as! AXUIElement?
    emitJSON([
        "moved": lowUci,
        "board_fen_before": placementBefore,
        "board_fen_after": placementAfter,
        "squares_after": squaresAfter,
        "window": windowSummary(win, index: idx, focusedWindow: focused),
    ])

case "new-game":
    let variantMap = ["normal": 0, "crazyhouse": 1, "suicide": 2, "losers": 3]
    let playersMap = [
        "human_vs_human": 0,
        "human_vs_computer": 1,
        "computer_vs_human": 2,
        "computer_vs_computer": 3,
        "game_center": 4,
    ]
    let sideMap = ["white": 0, "black": 1, "either": 2]

    let variantName = (flags["variant"] ?? "normal").lowercased()
    let playersName = (flags["players"] ?? "human_vs_computer").lowercased()
    let sideName = (flags["side"] ?? "white").lowercased()
    guard let vIdx = variantMap[variantName] else { fail("Invalid variant: \(variantName)") }
    guard let pIdx = playersMap[playersName] else { fail("Invalid players mode: \(playersName)") }
    guard let sIdx = sideMap[sideName] else { fail("Invalid side: \(sideName)") }
    let level = flags["level"].flatMap { Int($0) }
    let autoMatch = flags["auto-match"] == "true"

    let chess = ensureChessRunning(launchIfNeeded: true)
    let app = AXUIElementCreateApplication(chess.processIdentifier)
    activateChess(chess)

    // Trigger File/Game > New...
    _ = pressMenuItem(app: app, actionName: "new_game")

    var sheet: AXUIElement? = nil
    var sheetWin: AXUIElement? = nil
    for _ in 0..<25 {
        let wins = attr(app, "AXWindows") as? [AXUIElement] ?? []
        for w in wins {
            if let s = findFirst(w, maxDepth: 2, { strAttr($0, "AXRole") == "AXSheet" }),
               (findById(s, "_NS:398") != nil || findById(s, "_NS:435") != nil) {
                sheet = s
                sheetWin = w
                break
            }
        }
        if sheet != nil { break }
        usleep(120_000)
    }
    guard let ngSheet = sheet, let ngWin = sheetWin else {
        fail("New Game sheet did not appear in Chess.app")
    }

    var selectedVariant = ""
    var selectedPlayers = ""
    if let vPop = findById(ngSheet, "_NS:398") {
        selectedVariant = selectPopUpIndex(vPop, index: vIdx)
    }
    if let pPop = findById(ngSheet, "_NS:435") {
        selectedPlayers = selectPopUpIndex(pPop, index: pIdx)
    }
    usleep(200_000)
    if let radioGroup = findById(ngSheet, "_NS:276") ?? findFirst(ngSheet, maxDepth: 5, { strAttr($0, "AXRole") == "AXRadioGroup" }) {
        let radios = findAll(radioGroup, maxDepth: 3) { strAttr($0, "AXRole") == "AXRadioButton" }
        if sIdx < radios.count {
            _ = press(radios[sIdx])
            usleep(150_000)
        }
    }
    if let lv = level, let slider = findById(ngSheet, "_NS:321") ?? findFirst(ngSheet, maxDepth: 5, { strAttr($0, "AXRole") == "AXSlider" }) {
        setSlider(slider, value: max(1, min(12, lv)))
    }
    guard let startBtn = findById(ngSheet, "_NS:475") ?? findFirst(ngSheet, maxDepth: 5, {
        strAttr($0, "AXRole") == "AXButton" && (L.buttonPhrases["start"]?.contains(strAttr($0, "AXTitle").lowercased()) ?? false)
    }) else {
        fail("Start button not found in New Game sheet")
    }
    guard press(startBtn) else { fail("Failed to press Start in New Game sheet") }
    usleep(800_000)

    var autoMatched = false
    if playersName == "game_center" {
        usleep(1_000_000)
        if autoMatch {
            if let gcSheet = findFirst(ngWin, maxDepth: 2, { strAttr($0, "AXRole") == "AXSheet" }) {
                let btns = findAll(gcSheet, maxDepth: 8) { strAttr($0, "AXRole") == "AXButton" }
                for b in btns {
                    let t = strAttr(b, "AXTitle").lowercased()
                    if t.contains("play now") || t.contains("start") || t.contains("bắt đầu") || t.contains("chơi ngay") || t.contains("auto") {
                        if boolAttr(b, "AXEnabled") == true && press(b) {
                            autoMatched = true
                            usleep(500_000)
                            break
                        }
                    }
                }
            }
        }
    }

    let winsAfter = attr(app, "AXWindows") as? [AXUIElement] ?? []
    let focused = attr(app, "AXFocusedWindow") as! AXUIElement?
    let idx = winsAfter.firstIndex(where: { CFEqual($0, ngWin) }) ?? 0
    let targetAfter = winsAfter.indices.contains(idx) ? winsAfter[idx] : ngWin
    emitJSON([
        "started": true,
        "variant": variantName,
        "variant_label": selectedVariant,
        "players": playersName,
        "players_label": selectedPlayers,
        "side": sideName,
        "auto_matched": autoMatched,
        "window": windowSummary(targetAfter, index: idx, focusedWindow: focused),
        "sheet": sheetValue(of: targetAfter),
    ])

case "action":
    guard let actionName = flags["name"]?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased(), !actionName.isEmpty else {
        fail("Missing --name <action>")
    }
    if actionName == "open" {
        guard let openPath = flags["path"], !openPath.isEmpty else { fail("Missing --path for open action") }
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/open")
        proc.arguments = ["-a", "/System/Applications/Chess.app", openPath]
        try? proc.run()
        proc.waitUntilExit()
        guard proc.terminationStatus == 0 else { fail("open command failed for \(openPath)") }
        usleep(800_000)
        emitJSON(["ok": true, "action": "open", "path": openPath])
    }

    let chess = ensureChessRunning(launchIfNeeded: actionName == "shareplay")
    let app = AXUIElementCreateApplication(chess.processIdentifier)

    if actionName == "shareplay" {
        activateChess(chess)
        let title = pressMenuItem(app: app, actionName: "shareplay")
        usleep(400_000)
        emitJSON(["ok": true, "action": "shareplay", "detail": title])
    }

    let (win, idx) = selectWindow(app: app, selector: parseSelector(flags), allowSingleDefault: true)
    focusWindow(win, chess: chess)

    switch actionName {
    case "focus":
        let focused = attr(app, "AXFocusedWindow") as! AXUIElement?
        emitJSON(["ok": true, "action": "focus", "window": windowSummary(win, index: idx, focusedWindow: focused)])

    case "minimize":
        _ = setAttr(win, "AXMinimized", kCFBooleanTrue)
        usleep(200_000)
        emitJSON(["ok": true, "action": "minimize", "index": idx])

    case "close":
        if let closeBtn = attr(win, "AXCloseButton") {
            _ = press(closeBtn as! AXUIElement)
        } else {
            _ = pressMenuItem(app: app, actionName: "close")
        }
        usleep(350_000)
        emitJSON(["ok": true, "action": "close", "index": idx])

    case "takeback", "resign", "offer_draw", "show_hint", "show_last_move", "toggle_game_log", "toggle_edge_notation", "show_achievements", "toggle_fullscreen", "save":
        let mapKey: String
        switch actionName {
        case "toggle_game_log": mapKey = "game_log"
        case "toggle_edge_notation": mapKey = "edge_notation"
        case "show_achievements": mapKey = "achievements"
        case "toggle_fullscreen": mapKey = "fullscreen"
        default: mapKey = actionName
        }
        let menuTitle = pressMenuItem(app: app, actionName: mapKey)
        usleep(400_000)
        let focused = attr(app, "AXFocusedWindow") as! AXUIElement?
        emitJSON([
            "ok": true,
            "action": actionName,
            "detail": menuTitle,
            "window": windowSummary(win, index: idx, focusedWindow: focused),
            "sheet": sheetValue(of: win),
            "menus": menuStatesSnapshot(app: app),
        ])

    case "save_as":
        _ = pressMenuItem(app: app, actionName: "save_as")
        usleep(500_000)
        var detail = "Opened Save As dialog"
        if let targetPath = flags["path"], !targetPath.isEmpty {
            let url = URL(fileURLWithPath: targetPath)
            let dir = url.deletingLastPathComponent().path
            let fileName = url.lastPathComponent
            // Use Shift+Cmd+G (Go to Folder) inside Save sheet
            _ = postKeyChord(keyCode: 5, flags: [.maskCommand, .maskShift], pid: chess.processIdentifier)
            usleep(450_000)
            if let sheet = findFirst(win, maxDepth: 3, { strAttr($0, "AXRole") == "AXSheet" }),
               let combo = findFirst(sheet, maxDepth: 6, { strAttr($0, "AXRole") == "AXComboBox" || strAttr($0, "AXRole") == "AXTextField" }) {
                setTextField(combo, value: dir)
                _ = postKeyChord(keyCode: 36, flags: [], pid: chess.processIdentifier) // Return
                usleep(400_000)
            }
            if let sheet = findFirst(win, maxDepth: 3, { strAttr($0, "AXRole") == "AXSheet" }) {
                if let nameField = findFirst(sheet, maxDepth: 6, { strAttr($0, "AXRole") == "AXTextField" }) {
                    setTextField(nameField, value: fileName)
                }
                if let saveBtn = findFirst(sheet, maxDepth: 6, {
                    strAttr($0, "AXRole") == "AXButton" && (strAttr($0, "AXIdentifier") == "OKButton" || strAttr($0, "AXTitle").lowercased() == "save" || strAttr($0, "AXTitle").lowercased() == "lưu")
                }) {
                    _ = press(saveBtn)
                    usleep(500_000)
                    detail = "Saved to \(targetPath)"
                }
            }
        }
        emitJSON(["ok": true, "action": "save_as", "detail": detail, "sheet": sheetValue(of: win)])

    case "record_start", "record_stop":
        guard let mb = attr(app, "AXMenuBar") as! AXUIElement? else { fail("Menu bar unavailable") }
        let mbarItems = children(mb)
        guard mbarItems.count > 2 else { fail("Game menu unavailable") }
        let gameMenuBarItem = mbarItems[2]
        _ = press(gameMenuBarItem)
        usleep(300_000)
        let targetActionId = actionName == "record_start" ? "startRecordingWindowForSelectedMenuItem:" : "stopRecordingWindowForSelectedMenuItem:"
        let winTitle = strAttr(win, "AXTitle")
        let winShort = winTitle.components(separatedBy: " | ").first ?? winTitle
        let candidates = findAll(gameMenuBarItem, maxDepth: 5) { strAttr($0, "AXIdentifier") == targetActionId }
        var picked: AXUIElement? = candidates.first(where: {
            let t = strAttr($0, "AXTitle")
            return t == winShort || winTitle.hasPrefix(t) || t.contains(winShort)
        })
        if picked == nil && candidates.count == 1 {
            picked = candidates[0]
        }
        if let item = picked, boolAttr(item, "AXEnabled") != false {
            let lbl = strAttr(item, "AXTitle")
            guard press(item) else {
                _ = AXUIElementPerformAction(gameMenuBarItem, kAXCancelAction as CFString)
                fail("Failed to trigger \(actionName) for '\(lbl)'")
            }
            usleep(400_000)
            emitJSON(["ok": true, "action": actionName, "detail": lbl])
        } else {
            _ = AXUIElementPerformAction(gameMenuBarItem, kAXCancelAction as CFString)
            fail("Recording item '\(actionName)' not available for window '\(winTitle)'")
        }

    case "respond_dialog":
        guard let resp = flags["response"]?.trimmingCharacters(in: .whitespacesAndNewlines), !resp.isEmpty else {
            fail("Missing --response <accept|refuse|allow|ok|cancel|button_title>")
        }
        guard let sheet = findFirst(win, maxDepth: 2, { strAttr($0, "AXRole") == "AXSheet" }) else {
            fail("No active sheet or dialog on selected window")
        }
        let buttons = findAll(sheet, maxDepth: 8) { strAttr($0, "AXRole") == "AXButton" }
        let lowResp = resp.lowercased()
        let phraseSet = L.buttonPhrases[lowResp] ?? Set([lowResp])
        var matched: AXUIElement? = buttons.first(where: { phraseSet.contains(strAttr($0, "AXTitle").trimmingCharacters(in: .whitespacesAndNewlines).lowercased()) })
        if matched == nil {
            matched = buttons.first(where: { strAttr($0, "AXTitle").lowercased().contains(lowResp) })
        }
        guard let btn = matched else {
            let avail = buttons.map { strAttr($0, "AXTitle") }
            fail("No button matching '\(resp)' on active dialog. Available: \(avail.joined(separator: ", "))")
        }
        let title = strAttr(btn, "AXTitle")
        guard press(btn) else { fail("Failed to press dialog button '\(title)'") }
        usleep(400_000)
        let focused = attr(app, "AXFocusedWindow") as! AXUIElement?
        emitJSON([
            "ok": true,
            "action": "respond_dialog",
            "pressed": title,
            "window": windowSummary(win, index: idx, focusedWindow: focused),
            "sheet": sheetValue(of: win),
        ])

    default:
        fail("Unsupported action: \(actionName)")
    }

case "settings":
    let mode = (flags["mode"] ?? "get").lowercased()
    let chess = ensureChessRunning(launchIfNeeded: false)
    let app = AXUIElementCreateApplication(chess.processIdentifier)
    let (win, _) = selectWindow(app: app, selector: parseSelector(flags), allowSingleDefault: true)
    focusWindow(win, chess: chess)

    _ = pressMenuItem(app: app, actionName: "preferences")
    var prefSheet: AXUIElement? = nil
    for _ in 0..<20 {
        if let s = findFirst(win, maxDepth: 2, { strAttr($0, "AXRole") == "AXSheet" }) {
            prefSheet = s
            break
        }
        usleep(100_000)
    }
    guard let sheet = prefSheet else { fail("Preferences sheet did not open") }

    let boardPop = findById(sheet, "_NS:612")
    let piecePop = findById(sheet, "_NS:759")
    let levelSlider = findById(sheet, "_NS:12")
    let speakCompCb = findById(sheet, "_NS:801")
    let speakHumanCb = findById(sheet, "_NS:836")
    let primaryVoicePop = findById(sheet, "_NS:596")
    let altVoicePop = findById(sheet, "_NS:811")

    var applied = [String]()
    var warnings = [String]()
    var availableVoices = [String]()

    if mode == "set" {
        if let bs = flags["board-style"] {
            if let pop = boardPop {
                _ = selectPopUpMatching(pop, { L.matchesStyle($0, target: bs) }, label: "board_style=\(bs)")
                applied.append("board_style")
            } else {
                warnings.append("board_style popup unavailable in current renderer")
            }
        }
        if let ps = flags["piece-style"] {
            if let pop = piecePop {
                _ = selectPopUpMatching(pop, { L.matchesStyle($0, target: ps) }, label: "piece_style=\(ps)")
                applied.append("piece_style")
            } else {
                warnings.append("piece_style is unified with board_style when Apple Metal renderer is active")
            }
        }
        if let lvStr = flags["apple-level"], let lv = Int(lvStr) {
            if let sl = levelSlider {
                setSlider(sl, value: max(1, min(12, lv)))
                applied.append("apple_level")
            } else {
                warnings.append("apple_level slider is hidden for Human-vs-Human or Game Center windows")
            }
        }
        if let sm = flags["speak-moves"] {
            if let cb = speakCompCb {
                setCheckBox(cb, desired: sm == "true")
                applied.append("speak_moves")
            } else {
                warnings.append("speak_moves checkbox is hidden for this window")
            }
        }
        if let sh = flags["speak-human-moves"] {
            if let cb = speakHumanCb {
                setCheckBox(cb, desired: sh == "true")
                applied.append("speak_human_moves")
            }
        }
        if let pv = flags["primary-voice"], let pop = primaryVoicePop {
            let low = pv.lowercased()
            _ = selectPopUpMatching(pop, { $0.lowercased().contains(low) }, label: "primary_voice=\(pv)")
            applied.append("primary_voice")
        }
        if let av = flags["alternate-voice"], let pop = altVoicePop {
            let low = av.lowercased()
            _ = selectPopUpMatching(pop, { $0.lowercased().contains(low) }, label: "alternate_voice=\(av)")
            applied.append("alternate_voice")
        }
    } else {
        if let pop = altVoicePop ?? primaryVoicePop {
            availableVoices = listPopUpItems(pop)
        }
    }

    var settingsOut = [String: Any]()
    if let pop = boardPop { settingsOut["board_style"] = L.canonicalStyle(strAttr(pop, "AXValue")) }
    if let pop = piecePop { settingsOut["piece_style"] = L.canonicalStyle(strAttr(pop, "AXValue")) }
    if let sl = levelSlider, let v = intAttr(sl, "AXValue") { settingsOut["apple_level"] = v }
    if let cb = speakCompCb { settingsOut["speak_moves"] = (intAttr(cb, "AXValue") ?? 0) != 0 }
    if let cb = speakHumanCb { settingsOut["speak_human_moves"] = (intAttr(cb, "AXValue") ?? 0) != 0 }
    if let pop = primaryVoicePop { settingsOut["primary_voice"] = strAttr(pop, "AXValue") }
    if let pop = altVoicePop { settingsOut["alternate_voice"] = strAttr(pop, "AXValue") }

    let closeId = mode == "set" ? "_NS:889" : "_NS:894"
    if let btn = findById(sheet, closeId) {
        _ = press(btn)
        waitForSheetDismissed(win)
    }

    emitJSON([
        "mode": mode,
        "settings": settingsOut,
        "applied": applied,
        "warnings": warnings,
        "available_voices": availableVoices,
    ])

case "game-info":
    let mode = (flags["mode"] ?? "get").lowercased()
    let chess = ensureChessRunning(launchIfNeeded: false)
    let app = AXUIElementCreateApplication(chess.processIdentifier)
    let (win, _) = selectWindow(app: app, selector: parseSelector(flags), allowSingleDefault: true)
    focusWindow(win, chess: chess)

    let logWasVisible = isGameLogVisible(in: win)
    if !logWasVisible {
        _ = pressMenuItem(app: app, actionName: "game_log")
        usleep(350_000)
    }
    guard let editBtn = findById(win, "_NS:222", maxDepth: 6) else {
        if !logWasVisible { _ = pressMenuItem(app: app, actionName: "game_log") }
        fail("Edit Game Info button not found in window")
    }
    guard press(editBtn) else { fail("Failed to press Edit Game Info button") }

    var infoSheet: AXUIElement? = nil
    for _ in 0..<20 {
        if let s = findFirst(win, maxDepth: 2, { strAttr($0, "AXRole") == "AXSheet" }) {
            infoSheet = s
            break
        }
        usleep(100_000)
    }
    guard let sheet = infoSheet else { fail("Edit Game Info sheet did not open") }

    let fieldIds: [(String, String)] = [
        ("white", "_NS:668"),
        ("black", "_NS:679"),
        ("city", "_NS:690"),
        ("country", "_NS:701"),
        ("event", "_NS:712"),
    ]
    var applied = [String]()
    if mode == "set" {
        for (key, fid) in fieldIds {
            if let val = flags[key], let tf = findById(sheet, fid) {
                if boolAttr(tf, "AXEnabled") != false {
                    setTextField(tf, value: val)
                    applied.append(key)
                }
            }
        }
    }
    var infoOut = [String: Any]()
    for (key, fid) in fieldIds {
        if let tf = findById(sheet, fid) {
            infoOut[key] = strAttr(tf, "AXValue")
        }
    }
    let closeId = mode == "set" ? "_NS:644" : "_NS:650"
    if let btn = findById(sheet, closeId) {
        _ = press(btn)
        waitForSheetDismissed(win)
    }
    if !logWasVisible {
        _ = pressMenuItem(app: app, actionName: "game_log")
        usleep(200_000)
    }
    emitJSON(["mode": mode, "info": infoOut, "applied": applied])

default:
    fail("Unknown subcommand: \(subcmd)")
}
