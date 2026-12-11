import AppKit
import CoreGraphics
import Darwin
import Foundation
import QuartzCore

private let LEFT_ITEMS = [
    "sys.cpu", "sys.ram", "sys_pill", "sys.gap",
    "health.kcal", "health.protein", "health.fat", "health.carbs", "health_pill",
]
private let RIGHT_ITEMS = [
    "ai.refresh", "ai.agy_gem", "ai.agy_cl", "ai.gpt", "ai.ds", "ai.kimi", "ai_pill",
]

private let LEFT_W: CGFloat = 884.0
private let RIGHT_W: CGFloat = 807.0
private let PILL_H: CGFloat = 68.0
private let BAR_BOTTOM_OFFSET: CGFloat = 5.0
private let RESTING_PILL_BOTTOM_OFFSET: CGFloat = 9.0
private let MARGIN: CGFloat = 16.0
private let SIDE_EDGE_WIDTH: CGFloat = 4.0
private let SIDE_EDGE_HEIGHT: ClosedRange<CGFloat> = 24.0...56.0
private let KEEP_H: CGFloat = 96.0
private let KEEP_PAD: CGFloat = 28.0
private let GRACE_SEC: TimeInterval = 0.28
private let POLL_SEC: TimeInterval = 0.025 // 40 Hz
private let TILE_REFRESH_SEC: TimeInterval = 0.25

private let PID_PATH = "/tmp/sketchybar_corner_hover_\(getuid()).pid"
private let LOCK_PATH = "/tmp/sketchybar_corner_hover_\(getuid()).lock"
private let STARTUP_LOCK_PATH = "/tmp/sketchybar_corner_hover_\(getuid()).startup.lock"
private let TILES_DIR = URL(fileURLWithPath: NSTemporaryDirectory(), isDirectory: true)
    .appendingPathComponent("sketchybar_tiles_\(getuid())", isDirectory: true)

nonisolated(unsafe) private var lockFd: Int32 = -1

private func resolveRootDir() -> URL {
    let exe = URL(fileURLWithPath: CommandLine.arguments[0]).resolvingSymlinksInPath()
    let candidate = exe.deletingLastPathComponent().deletingLastPathComponent()
    if FileManager.default.fileExists(atPath: candidate.appendingPathComponent("assets/refresh.png").path) {
        return candidate
    }
    return URL(fileURLWithPath: NSHomeDirectory(), isDirectory: true)
        .appendingPathComponent(".config/sketchybar", isDirectory: true)
}

private let ROOT_DIR = resolveRootDir()
private let ASSETS_DIR = ROOT_DIR.appendingPathComponent("assets", isDirectory: true)
private let PLUGINS_DIR = ROOT_DIR.appendingPathComponent("plugins", isDirectory: true)

private func findSketchyBar() -> String {
    var candidates = ["/opt/homebrew/bin/sketchybar", "/usr/local/bin/sketchybar"]
    if let pathEnv = ProcessInfo.processInfo.environment["PATH"] {
        for dir in pathEnv.split(separator: ":") {
            candidates.append(String(dir) + "/sketchybar")
        }
    }
    for candidate in candidates where FileManager.default.isExecutableFile(atPath: candidate) {
        return candidate
    }
    return "/opt/homebrew/bin/sketchybar"
}

private let SKETCHYBAR_BIN = findSketchyBar()

private enum Side: Equatable {
    case left
    case right
}

private struct OverlayTarget: Equatable {
    let displayId: Int
    let side: Side
}

private struct DisplaySpec {
    let id: Int
    let directId: CGDirectDisplayID
    let cgFrame: CGRect
    let nsScreen: NSScreen
    let leftFits: Bool
    let rightFits: Bool
}

private struct RestingBarState: Equatable {
    let leftDisplays: [Int]
    let rightDisplays: [Int]
}

@discardableResult
private func runProcess(_ executable: String, _ args: [String], env: [String: String]? = nil) -> (status: Int32, stdout: Data) {
    let proc = Process()
    proc.executableURL = URL(fileURLWithPath: executable)
    proc.arguments = args
    if let env {
        var merged = ProcessInfo.processInfo.environment
        for (k, v) in env { merged[k] = v }
        proc.environment = merged
    }
    let outPipe = Pipe()
    proc.standardOutput = outPipe
    proc.standardError = FileHandle.nullDevice
    do {
        try proc.run()
    } catch {
        return (-1, Data())
    }
    let data = outPipe.fileHandleForReading.readDataToEndOfFile()
    proc.waitUntilExit()
    return (proc.terminationStatus, data)
}

private func runExecutableAsync(_ executable: String, _ args: [String], envExtra: [String: String] = [:]) {
    DispatchQueue.global(qos: .userInitiated).async {
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: executable)
        proc.arguments = args
        if !envExtra.isEmpty {
            var merged = ProcessInfo.processInfo.environment
            for (k, v) in envExtra { merged[k] = v }
            proc.environment = merged
        }
        proc.standardOutput = FileHandle.nullDevice
        proc.standardError = FileHandle.nullDevice
        do {
            try proc.run()
            proc.waitUntilExit()
        } catch {
            // Best-effort click action
        }
    }
}

private func isSketchyBarRunning() -> Bool {
    runProcess("/usr/bin/pgrep", ["-u", "\(getuid())", "-x", "sketchybar"]).status == 0
}

private func otherCornerHoverPids(myPid: Int32) -> [Int32] {
    let res = runProcess("/usr/bin/pgrep", ["-u", "\(getuid())", "-x", "corner_hover"])
    guard res.status == 0,
          let text = String(data: res.stdout, encoding: .utf8) else {
        return []
    }
    return text
        .split(whereSeparator: \.isNewline)
        .compactMap { Int32($0.trimmingCharacters(in: .whitespaces)) }
        .filter { $0 > 0 && $0 != myPid }
}

private func terminatePriorInstances(myPid: Int32) {
    let targets = otherCornerHoverPids(myPid: myPid).filter { pid in
        let commRes = runProcess("/bin/ps", ["-p", "\(pid)", "-o", "comm="])
        let comm = String(data: commRes.stdout, encoding: .utf8) ?? ""
        return commRes.status == 0 && comm.contains("corner_hover")
    }
    guard !targets.isEmpty else { return }

    for pid in targets { kill(pid, SIGTERM) }
    for _ in 0..<15 {
        usleep(20_000)
        if targets.allSatisfy({ kill($0, 0) != 0 }) {
            return
        }
    }
    for pid in targets where kill(pid, 0) == 0 {
        kill(pid, SIGKILL)
    }
    for _ in 0..<10 {
        usleep(20_000)
        if targets.allSatisfy({ kill($0, 0) != 0 }) {
            return
        }
    }
}

private func acquireSingleInstanceLock() {
    let fm = FileManager.default
    let myPid = getpid()

    let startupFd = open(STARTUP_LOCK_PATH, O_CREAT | O_RDWR, 0o600)
    if startupFd >= 0 {
        _ = fcntl(startupFd, F_SETFD, FD_CLOEXEC)
        _ = flock(startupFd, LOCK_EX)
    }
    defer {
        if startupFd >= 0 {
            _ = flock(startupFd, LOCK_UN)
            close(startupFd)
        }
    }

    terminatePriorInstances(myPid: myPid)

    let fd = open(LOCK_PATH, O_CREAT | O_RDWR, 0o600)
    if fd >= 0 {
        _ = fcntl(fd, F_SETFD, FD_CLOEXEC)
        lockFd = fd
        _ = flock(fd, LOCK_EX)
    }

    let tmpPath = "\(PID_PATH).\(myPid).tmp"
    try? "\(myPid)\n".write(toFile: tmpPath, atomically: false, encoding: .utf8)
    _ = rename(tmpPath, PID_PATH)
    try? fm.removeItem(atPath: tmpPath)
}

private func cleanupPidFile() {
    let myPidStr = "\(getpid())"
    if let raw = try? String(contentsOfFile: PID_PATH, encoding: .utf8),
       raw.trimmingCharacters(in: .whitespacesAndNewlines) == myPidStr {
        try? FileManager.default.removeItem(atPath: PID_PATH)
    }
    if lockFd >= 0 {
        close(lockFd)
        lockFd = -1
    }
}

private func estimateDockReserve() -> Double {
    let res = runProcess("/usr/bin/defaults", ["export", "com.apple.dock", "-"])
    guard res.status == 0,
          let plist = try? PropertyListSerialization.propertyList(from: res.stdout, format: nil) as? [String: Any] else {
        return 1200.0
    }
    let autohide = (plist["autohide"] as? Bool) ?? ((plist["autohide"] as? Int ?? 0) != 0)
    if autohide { return 0.0 }
    if let orientation = plist["orientation"] as? String, orientation != "bottom" {
        return 0.0
    }
    let apps = (plist["persistent-apps"] as? [Any])?.count ?? 10
    let others = (plist["persistent-others"] as? [Any])?.count ?? 1
    let tilesize = (plist["tilesize"] as? Double) ?? 55.0
    return Double(apps + others + 5) * (tilesize + 6.0)
}

private func nsScreenForDisplay(_ directId: CGDirectDisplayID) -> NSScreen? {
    for s in NSScreen.screens {
        if let num = s.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber,
           num.uint32Value == directId {
            return s
        }
    }
    return nil
}

private func queryDisplays() -> (specs: [DisplaySpec], incomplete: Bool) {
    let res = runProcess(SKETCHYBAR_BIN, ["--query", "displays"])
    guard res.status == 0,
          let json = try? JSONSerialization.jsonObject(with: res.stdout) as? [[String: Any]] else {
        return ([], true)
    }

    let dockReserve = estimateDockReserve()
    var specs: [DisplaySpec] = []

    for entry in json {
        guard let id = entry["arrangement-id"] as? Int,
              let directRaw = entry["DirectDisplayID"] as? Int,
              let frameDict = entry["frame"] as? [String: Any],
              let x = frameDict["x"] as? Double,
              let y = frameDict["y"] as? Double,
              let w = frameDict["w"] as? Double,
              let h = frameDict["h"] as? Double,
              let screen = nsScreenForDisplay(CGDirectDisplayID(directRaw)) else {
            continue
        }
        let usableW = w - 2.0 * Double(MARGIN)
        let sideSpace = (w - min(w, dockReserve)) / 2.0 - Double(MARGIN)
        let bothFit = Double(LEFT_W + RIGHT_W + 40.0) <= usableW
        let leftFits = bothFit && Double(LEFT_W) <= sideSpace
        let rightFits = bothFit && Double(RIGHT_W) <= sideSpace
        specs.append(DisplaySpec(
            id: id,
            directId: CGDirectDisplayID(directRaw),
            cgFrame: CGRect(x: x, y: y, width: w, height: h),
            nsScreen: screen,
            leftFits: leftFits,
            rightFits: rightFits
        ))
    }
    let sorted = specs.sorted { $0.id < $1.id }
    let incomplete = sorted.count < json.count || sorted.count != NSScreen.screens.count
    return (sorted, incomplete)
}

private func latestTileURL(name: String) -> URL? {
    let fm = FileManager.default
    let candidates = ["\(name)_0.png", "\(name)_1.png"].map { TILES_DIR.appendingPathComponent($0) }
    var bestURL: URL?
    var bestDate: Date = .distantPast
    for url in candidates where fm.fileExists(atPath: url.path) {
        let attrs = try? fm.attributesOfItem(atPath: url.path)
        let mtime = (attrs?[.modificationDate] as? Date) ?? .distantPast
        if bestURL == nil || mtime >= bestDate {
            bestURL = url
            bestDate = mtime
        }
    }
    return bestURL
}

private func loadRetinaPNG(at url: URL) -> (image: NSImage, widthPt: CGFloat, heightPt: CGFloat)? {
    guard let data = try? Data(contentsOf: url),
          let rep = NSBitmapImageRep(data: data),
          rep.pixelsWide > 0, rep.pixelsHigh > 0 else {
        return nil
    }
    let wPt = CGFloat(rep.pixelsWide) / 2.0
    let hPt = CGFloat(rep.pixelsHigh) / 2.0
    let img = NSImage(size: NSSize(width: wPt, height: hPt))
    img.addRepresentation(rep)
    return (img, wPt, hPt)
}

private final class PillBoxView: NSView {
    struct SlotSpec {
        let tileName: String?
        let staticURL: URL?
        let fallbackWidth: CGFloat
        let heightPt: CGFloat
        let yPt: CGFloat
        let leftPadPt: CGFloat
        let onClick: (() -> Void)?

        init(
            tileName: String?,
            staticURL: URL?,
            fallbackWidth: CGFloat,
            heightPt: CGFloat,
            yPt: CGFloat,
            leftPadPt: CGFloat,
            onClick: (() -> Void)? = nil
        ) {
            self.tileName = tileName
            self.staticURL = staticURL
            self.fallbackWidth = fallbackWidth
            self.heightPt = heightPt
            self.yPt = yPt
            self.leftPadPt = leftPadPt
            self.onClick = onClick
        }
    }

    private struct ActiveSlot {
        let spec: SlotSpec
        let view: NSImageView
        var lastPath: String = ""
        var lastMtime: Date = .distantPast
        var widthPt: CGFloat
        var hitFrame: CGRect = .zero
    }

    private var slots: [ActiveSlot] = []
    private let trailingPadPt: CGFloat
    var onClick: (() -> Void)?

    init(specs: [SlotSpec], trailingPadPt: CGFloat = 0, onClick: (() -> Void)? = nil) {
        self.trailingPadPt = trailingPadPt
        self.onClick = onClick
        super.init(frame: .zero)
        for s in specs {
            let iv = NSImageView(frame: .zero)
            iv.imageScaling = .scaleProportionallyUpOrDown
            iv.imageAlignment = .alignCenter
            addSubview(iv)
            slots.append(ActiveSlot(spec: s, view: iv, widthPt: s.fallbackWidth))
        }
        _ = reloadTiles(force: true)
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError() }

    override func draw(_ dirtyRect: NSRect) {
        let rect = bounds.insetBy(dx: 0.5, dy: 0.5)
        let path = NSBezierPath(roundedRect: rect, xRadius: 20.0, yRadius: 20.0)
        NSColor(srgbRed: 28.0 / 255.0, green: 28.0 / 255.0, blue: 32.0 / 255.0, alpha: 240.0 / 255.0).setFill()
        path.fill()
        NSColor(srgbRed: 1.0, green: 1.0, blue: 1.0, alpha: 51.0 / 255.0).setStroke()
        path.lineWidth = 1.0
        path.stroke()
    }

    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

    override func hitTest(_ point: NSPoint) -> NSView? {
        super.hitTest(point) != nil ? self : nil
    }

    override func mouseDown(with event: NSEvent) {
        let pt = convert(event.locationInWindow, from: nil)
        for slot in slots where slot.hitFrame.contains(pt) {
            if let slotAction = slot.spec.onClick {
                slotAction()
                return
            }
        }
        onClick?()
    }

    @discardableResult
    func reloadTiles(force: Bool = false) -> CGFloat {
        let fm = FileManager.default
        var curX: CGFloat = 0.0

        for i in slots.indices {
            let slotLeft = curX
            curX += slots[i].spec.leftPadPt
            let url: URL? = slots[i].spec.tileName.flatMap(latestTileURL(name:)) ?? slots[i].spec.staticURL
            if let url {
                let mtime = ((try? fm.attributesOfItem(atPath: url.path))?[.modificationDate] as? Date) ?? .distantPast
                if force || url.path != slots[i].lastPath || mtime > slots[i].lastMtime {
                    if let loaded = loadRetinaPNG(at: url) {
                        slots[i].view.image = loaded.image
                        slots[i].widthPt = (slots[i].spec.tileName != nil) ? loaded.widthPt : slots[i].spec.fallbackWidth
                        slots[i].lastPath = url.path
                        slots[i].lastMtime = mtime
                    }
                }
            }
            let w = slots[i].widthPt
            let h = slots[i].spec.heightPt
            let y = slots[i].spec.yPt
            slots[i].view.frame = CGRect(x: curX, y: y, width: w, height: h)
            slots[i].hitFrame = CGRect(x: slotLeft, y: 0, width: slots[i].spec.leftPadPt + w, height: PILL_H)
            curX += w
        }
        return curX + trailingPadPt
    }
}

private final class OverlayPanel: NSPanel {
    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }
}

private final class OverlayManager {
    private var displays: [DisplaySpec] = []
    private var baseLeft: [Int] = []
    private var baseRight: [Int] = []
    private var lastResting: RestingBarState?

    private var activeOverlay: OverlayTarget?
    private var previousEdge: OverlayTarget?
    private var exitStart: TimeInterval?
    private var lastTileReload: TimeInterval = 0
    var pendingRetry = false

    private let leftPanel: OverlayPanel
    private let rightPanel: OverlayPanel
    private let sysPillView: PillBoxView
    private let healthPillView: PillBoxView
    private let aiPillView: PillBoxView
    private var rightTotalW: CGFloat = RIGHT_W

    init() {
        sysPillView = PillBoxView(specs: [
            .init(tileName: "sys_cpu", staticURL: nil, fallbackWidth: 117, heightPt: 52, yPt: 8, leftPadPt: 0),
            .init(tileName: "sys_ram", staticURL: nil, fallbackWidth: 116, heightPt: 52, yPt: 8, leftPadPt: 0),
        ], onClick: {
            runExecutableAsync("/usr/bin/open", ["-a", "Activity Monitor"])
        })
        sysPillView.frame = CGRect(x: 0, y: 0, width: 233, height: PILL_H)

        let healthScript = PLUGINS_DIR.appendingPathComponent("health_macros.sh").path
        healthPillView = PillBoxView(specs: [
            .init(tileName: "health_kcal", staticURL: nil, fallbackWidth: 177, heightPt: 52, yPt: 8, leftPadPt: 0),
            .init(tileName: "health_protein", staticURL: nil, fallbackWidth: 157, heightPt: 52, yPt: 8, leftPadPt: 0),
            .init(tileName: "health_fat", staticURL: nil, fallbackWidth: 149, heightPt: 52, yPt: 8, leftPadPt: 0),
            .init(tileName: "health_carbs", staticURL: nil, fallbackWidth: 158, heightPt: 52, yPt: 8, leftPadPt: 0),
        ], onClick: {
            runExecutableAsync("/usr/bin/open", ["https://health.adrofa.ru/food-log"])
            runExecutableAsync(healthScript, [])
        })
        healthPillView.frame = CGRect(x: 243, y: 0, width: 641, height: PILL_H)

        let aiScript = PLUGINS_DIR.appendingPathComponent("ai_usage.sh").path
        aiPillView = PillBoxView(specs: [
            .init(tileName: nil, staticURL: ASSETS_DIR.appendingPathComponent("refresh.png"), fallbackWidth: 38, heightPt: 38, yPt: 15, leftPadPt: 16, onClick: {
                runExecutableAsync(aiScript, [], envExtra: ["AI_MANUAL": "1"])
            }),
            .init(tileName: "ai_agy_gem", staticURL: nil, fallbackWidth: 174, heightPt: 52, yPt: 8, leftPadPt: 0, onClick: {
                runExecutableAsync("/usr/bin/open", ["-a", "Antigravity"])
            }),
            .init(tileName: "ai_agy_cl", staticURL: nil, fallbackWidth: 159, heightPt: 52, yPt: 8, leftPadPt: 0, onClick: {
                runExecutableAsync("/usr/bin/open", ["-a", "Antigravity"])
            }),
            .init(tileName: "ai_gpt", staticURL: nil, fallbackWidth: 151, heightPt: 52, yPt: 8, leftPadPt: 0, onClick: {
                runExecutableAsync("/usr/bin/open", ["-a", "ChatGPT"])
            }),
            .init(tileName: "ai_ds", staticURL: nil, fallbackWidth: 109, heightPt: 52, yPt: 8, leftPadPt: 0, onClick: {
                runExecutableAsync("/usr/bin/open", ["-a", "DeepSeek Harness"])
            }),
            .init(tileName: "ai_kimi", staticURL: nil, fallbackWidth: 160, heightPt: 52, yPt: 8, leftPadPt: 0, onClick: {
                runExecutableAsync("/usr/bin/open", ["-a", "Kimi"])
            }),
        ])

        leftPanel = OverlayManager.makePanel(width: LEFT_W)
        leftPanel.contentView?.addSubview(sysPillView)
        leftPanel.contentView?.addSubview(healthPillView)

        rightPanel = OverlayManager.makePanel(width: RIGHT_W)
        rightPanel.contentView?.addSubview(aiPillView)
        _ = layoutRightPill()
    }

    private static func makePanel(width: CGFloat) -> OverlayPanel {
        let p = OverlayPanel(
            contentRect: CGRect(x: 0, y: 0, width: width, height: PILL_H),
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        p.isOpaque = false
        p.backgroundColor = .clear
        p.hasShadow = false
        p.level = NSWindow.Level(rawValue: Int(CGWindowLevelForKey(.statusWindow)))
        p.collectionBehavior = [.canJoinAllSpaces, .stationary, .ignoresCycle, .fullScreenAuxiliary]
        p.ignoresMouseEvents = false
        p.alphaValue = 0
        let root = NSView(frame: CGRect(x: 0, y: 0, width: width, height: PILL_H))
        root.wantsLayer = true
        p.contentView = root
        return p
    }

    @discardableResult
    private func layoutRightPill(force: Bool = false) -> CGFloat {
        let w = max(200, aiPillView.reloadTiles(force: force))
        rightTotalW = w
        aiPillView.frame = CGRect(x: 0, y: 0, width: w, height: PILL_H)
        return w
    }

    func resetRestingCache() {
        lastResting = nil
    }

    func refreshGeometry() {
        previousEdge = nil
        if activeOverlay != nil {
            hideOverlay(animated: false)
        }

        let (fetched, incomplete) = queryDisplays()
        guard !fetched.isEmpty else {
            displays = []
            pendingRetry = true
            return
        }
        displays = fetched
        baseLeft = displays.filter(\.leftFits).map(\.id).sorted()
        baseRight = displays.filter(\.rightFits).map(\.id).sorted()

        pendingRetry = incomplete
        syncRestingSketchyBar()
    }

    private func syncRestingSketchyBar() {
        let resting = RestingBarState(
            leftDisplays: baseLeft,
            rightDisplays: baseRight
        )
        guard resting != lastResting else { return }
        if applyRestingSketchyBar(resting) {
            lastResting = resting
        } else {
            lastResting = nil
            pendingRetry = true
        }
    }

    private func isRestingPill(_ target: OverlayTarget) -> Bool {
        (target.side == .left ? baseLeft : baseRight).contains(target.displayId)
    }

    private func coverMask(for pill: CGRect) -> CAShapeLayer? {
        let windows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements],
                                                kCGNullWindowID) as? [[String: Any]] ?? []
        let path = CGMutablePath()
        for window in windows {
            guard window[kCGWindowLayer as String] as? Int == Int(CGWindowLevelForKey(.normalWindow)),
                  let alpha = window[kCGWindowAlpha as String] as? Double, alpha > 0,
                  let bounds = window[kCGWindowBounds as String] as? NSDictionary,
                  let rect = CGRect(dictionaryRepresentation: bounds) else { continue }
            let covered = pill.intersection(rect)
            guard !covered.isEmpty else { continue }
            path.addRect(CGRect(x: covered.minX - pill.minX, y: pill.maxY - covered.maxY,
                                width: covered.width, height: covered.height))
        }
        guard !path.isEmpty else { return nil }
        let mask = CAShapeLayer()
        mask.frame = CGRect(origin: .zero, size: pill.size)
        mask.path = path
        return mask
    }

    @discardableResult
    private func positionOverlay(_ panel: OverlayPanel, for target: OverlayTarget,
                                 on display: DisplaySpec, width: CGFloat) -> Bool {
        let sf = display.nsScreen.frame
        let x = target.side == .left ? sf.minX + MARGIN : sf.maxX - MARGIN - width
        let resting = isRestingPill(target)
        let offset = resting ? RESTING_PILL_BOTTOM_OFFSET : BAR_BOTTOM_OFFSET
        let mask: CAShapeLayer?
        if resting {
            let f = display.cgFrame
            let quartzFrame = CGRect(x: f.minX + x - sf.minX, y: f.maxY - offset - PILL_H,
                                     width: width, height: PILL_H)
            guard let covered = coverMask(for: quartzFrame) else { return false }
            mask = covered
        } else {
            mask = nil
        }
        let frame = CGRect(x: x, y: sf.minY + offset, width: width, height: PILL_H)
        if panel.frame != frame {
            panel.setFrame(frame, display: true)
        }
        let layer = panel.contentView?.layer
        let currentMask = layer?.mask as? CAShapeLayer
        if currentMask?.path != mask?.path || currentMask?.frame != mask?.frame {
            layer?.mask = mask
        }
        return true
    }

    @discardableResult
    private func applyRestingSketchyBar(_ state: RestingBarState) -> Bool {
        var args: [String] = []
        if state.leftDisplays.isEmpty {
            for item in LEFT_ITEMS { args.append(contentsOf: ["--set", item, "drawing=off"]) }
        } else {
            let maskStr = state.leftDisplays.map(String.init).joined(separator: ",")
            for item in LEFT_ITEMS { args.append(contentsOf: ["--set", item, "drawing=on", "display=\(maskStr)"]) }
        }
        if state.rightDisplays.isEmpty {
            for item in RIGHT_ITEMS { args.append(contentsOf: ["--set", item, "drawing=off"]) }
        } else {
            let maskStr = state.rightDisplays.map(String.init).joined(separator: ",")
            for item in RIGHT_ITEMS { args.append(contentsOf: ["--set", item, "drawing=on", "display=\(maskStr)"]) }
        }
        let barHidden = state.leftDisplays.isEmpty && state.rightDisplays.isEmpty
        args.append(contentsOf: ["--bar", "hidden=\(barHidden ? "on" : "off")"])
        return runProcess(SKETCHYBAR_BIN, args).status == 0
    }

    func tick(now: TimeInterval) {
        guard !displays.isEmpty,
              let pt = CGEvent(source: nil)?.location else {
            return
        }

        let hoveredEdge = detectEdge(at: pt)
        let enteredEdge = hoveredEdge != previousEdge ? hoveredEdge : nil
        previousEdge = hoveredEdge

        if let active = activeOverlay {
            if (now - lastTileReload) >= TILE_REFRESH_SEC {
                lastTileReload = now
                refreshVisibleTiles(for: active)
                if activeOverlay == nil { return }
            }

            if let edge = enteredEdge, edge != active, showOverlay(edge, now: now) {
                return
            }

            if let spec = displays.first(where: { $0.id == active.displayId }),
               isInsideKeepStrip(pt: pt, cgFrame: spec.cgFrame, side: active.side) {
                exitStart = nil
            } else {
                if exitStart == nil {
                    exitStart = now
                } else if let es = exitStart, (now - es) >= GRACE_SEC {
                    hideOverlay(animated: true)
                }
            }
            return
        }

        if let edge = enteredEdge {
            showOverlay(edge, now: now)
        }
    }

    private func detectEdge(at pt: CGPoint) -> OverlayTarget? {
        for d in displays {
            let f = d.cgFrame
            guard f.contains(pt), SIDE_EDGE_HEIGHT.contains(f.maxY - pt.y) else {
                continue
            }
            if pt.x <= f.minX + SIDE_EDGE_WIDTH {
                return OverlayTarget(displayId: d.id, side: .left)
            }
            if pt.x >= f.maxX - SIDE_EDGE_WIDTH {
                return OverlayTarget(displayId: d.id, side: .right)
            }
        }
        return nil
    }

    private func isInsideKeepStrip(pt: CGPoint, cgFrame f: CGRect, side: Side) -> Bool {
        guard pt.y >= f.maxY - KEEP_H && pt.y <= f.maxY else {
            return false
        }
        switch side {
        case .left:
            return pt.x >= f.minX && pt.x <= f.minX + MARGIN + LEFT_W + KEEP_PAD
        case .right:
            return pt.x >= f.maxX - MARGIN - rightTotalW - KEEP_PAD && pt.x <= f.maxX
        }
    }

    private func refreshVisibleTiles(for target: OverlayTarget) {
        guard let display = displays.first(where: { $0.id == target.displayId }) else { return }
        switch target.side {
        case .left:
            _ = sysPillView.reloadTiles()
            _ = healthPillView.reloadTiles()
            if isRestingPill(target), !positionOverlay(leftPanel, for: target, on: display, width: LEFT_W) {
                hideOverlay(animated: false)
            }
        case .right:
            let prevW = rightTotalW
            let newW = layoutRightPill()
            if (isRestingPill(target) || abs(newW - prevW) > 0.5),
               !positionOverlay(rightPanel, for: target, on: display, width: newW) {
                hideOverlay(animated: false)
            }
        }
    }

    @discardableResult
    private func showOverlay(_ target: OverlayTarget, now: TimeInterval) -> Bool {
        guard let spec = displays.first(where: { $0.id == target.displayId }) else { return false }

        let resting = isRestingPill(target)
        let panel: OverlayPanel
        let width: CGFloat

        switch target.side {
        case .left:
            _ = sysPillView.reloadTiles(force: true)
            _ = healthPillView.reloadTiles(force: true)
            width = LEFT_W
            panel = leftPanel
        case .right:
            width = layoutRightPill(force: true)
            panel = rightPanel
        }
        guard positionOverlay(panel, for: target, on: spec, width: width) else { return false }
        if let prev = activeOverlay, prev.side != target.side {
            let prevPanel = (prev.side == .left) ? leftPanel : rightPanel
            prevPanel.alphaValue = 0
            prevPanel.orderOut(nil)
        }

        activeOverlay = target
        exitStart = nil
        lastTileReload = now
        panel.alphaValue = resting ? 1 : 0
        panel.orderFrontRegardless()
        if !resting {
            NSAnimationContext.runAnimationGroup { ctx in
                ctx.duration = 0.10
                panel.animator().alphaValue = 1.0
            }
        }
        return true
    }

    private func hideOverlay(animated: Bool) {
        guard let prev = activeOverlay else { return }
        activeOverlay = nil
        exitStart = nil
        let panel = (prev.side == .left) ? leftPanel : rightPanel

        if !animated || isRestingPill(prev) {
            panel.alphaValue = 0
            panel.orderOut(nil)
            return
        }

        NSAnimationContext.runAnimationGroup({ ctx in
            ctx.duration = 0.12
            panel.animator().alphaValue = 0.0
        }, completionHandler: { [weak self] in
            Task { @MainActor in
                guard let self else { return }
                let stillSameHidden = (self.activeOverlay?.side != prev.side)
                if stillSameHidden {
                    panel.orderOut(nil)
                }
            }
        })
    }

    func renderTestSnapshots(to outDir: URL) -> Int32 {
        _ = sysPillView.reloadTiles(force: true)
        _ = healthPillView.reloadTiles(force: true)
        let rightW = layoutRightPill(force: true)

        let leftContainer = NSView(frame: CGRect(x: 0, y: 0, width: LEFT_W, height: PILL_H))
        sysPillView.removeFromSuperview()
        healthPillView.removeFromSuperview()
        leftContainer.addSubview(sysPillView)
        leftContainer.addSubview(healthPillView)

        let rightContainer = NSView(frame: CGRect(x: 0, y: 0, width: rightW, height: PILL_H))
        aiPillView.removeFromSuperview()
        rightContainer.addSubview(aiPillView)

        for (view, fileName) in [
            (leftContainer, "overlay_test_left.png"),
            (rightContainer, "overlay_test_right.png"),
        ] {
            guard let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds) else { return 1 }
            view.cacheDisplay(in: view.bounds, to: rep)
            guard let png = rep.representation(using: .png, properties: [:]) else { return 1 }
            do {
                try png.write(to: outDir.appendingPathComponent(fileName))
            } catch {
                return 1
            }
        }
        return 0
    }
}

private func runMain() {
    let app = NSApplication.shared
    app.setActivationPolicy(.accessory)

    if let idx = CommandLine.arguments.firstIndex(of: "--test-render"),
       idx + 1 < CommandLine.arguments.count {
        let outDir = URL(fileURLWithPath: CommandLine.arguments[idx + 1], isDirectory: true)
        let mgr = OverlayManager()
        exit(mgr.renderTestSnapshots(to: outDir))
    }

    acquireSingleInstanceLock()
    atexit(cleanupPidFile)

    let manager = OverlayManager()
    manager.refreshGeometry()

    signal(SIGUSR1, SIG_IGN)
    let usr1Src = DispatchSource.makeSignalSource(signal: SIGUSR1, queue: .main)
    usr1Src.setEventHandler {
        manager.resetRestingCache()
        manager.refreshGeometry()
    }
    usr1Src.resume()

    signal(SIGTERM, SIG_IGN)
    let termSrc = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
    termSrc.setEventHandler {
        cleanupPidFile()
        app.terminate(nil)
    }
    termSrc.resume()

    signal(SIGINT, SIG_IGN)
    let intSrc = DispatchSource.makeSignalSource(signal: SIGINT, queue: .main)
    intSrc.setEventHandler {
        cleanupPidFile()
        app.terminate(nil)
    }
    intSrc.resume()

    let screenObs = NotificationCenter.default.addObserver(
        forName: NSApplication.didChangeScreenParametersNotification,
        object: nil,
        queue: .main
    ) { _ in
        manager.refreshGeometry()
    }

    let wsCenter = NSWorkspace.shared.notificationCenter
    let wakeRefresh: (Notification) -> Void = { _ in
        manager.resetRestingCache()
        manager.refreshGeometry()
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.6) {
            if manager.pendingRetry || !NSScreen.screens.isEmpty {
                manager.resetRestingCache()
                manager.refreshGeometry()
            }
        }
    }
    let screensWakeObs = wsCenter.addObserver(
        forName: NSWorkspace.screensDidWakeNotification,
        object: nil,
        queue: .main,
        using: wakeRefresh
    )
    let sysWakeObs = wsCenter.addObserver(
        forName: NSWorkspace.didWakeNotification,
        object: nil,
        queue: .main,
        using: wakeRefresh
    )

    var tickCount = 0
    let timer = Timer.scheduledTimer(withTimeInterval: POLL_SEC, repeats: true) { _ in
        tickCount += 1
        if manager.pendingRetry && tickCount % 10 == 0 && !NSScreen.screens.isEmpty {
            manager.refreshGeometry()
        }
        if tickCount % 200 == 0 && !isSketchyBarRunning() {
            cleanupPidFile()
            app.terminate(nil)
            return
        }
        manager.tick(now: ProcessInfo.processInfo.systemUptime)
    }

    withExtendedLifetime((usr1Src, termSrc, intSrc, screenObs, screensWakeObs, sysWakeObs, timer)) {
        app.run()
    }
}

runMain()
