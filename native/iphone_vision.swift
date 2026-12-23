import Foundation
import AppKit
import Vision
import AVFoundation
import CoreMedia
import CoreMediaIO
import CoreVideo
import CoreGraphics
import ScreenCaptureKit
import CoreImage
import ImageIO
import UniformTypeIdentifiers
import ApplicationServices

// MARK: - Constants & Timing

private let defaultWidth: Double = 420.0
private let defaultHeight: Double = 912.0
private let defaultLangs: [String] = ["zh-Hans", "en-US"]
private let mirrorBundleIDs: [String] = [
    "com.apple.ScreenContinuity",
    "com.apple.PhoneMirroring"
]

@inline(__always)
private func nowNanos() -> UInt64 {
    DispatchTime.now().uptimeNanoseconds
}

@inline(__always)
private func elapsedMs(since start: UInt64) -> Double {
    let diff = Double(nowNanos() - start) / 1_000_000.0
    return (diff * 100.0).rounded() / 100.0
}

@inline(__always)
private func round2(_ v: Double) -> Double {
    (v * 100.0).rounded() / 100.0
}

@inline(__always)
private func round4(_ v: Double) -> Double {
    (v * 10000.0).rounded() / 10000.0
}

// MARK: - JSON Helpers

private func emitJSON(_ object: [String: Any], toStderr: Bool = false) {
    guard JSONSerialization.isValidJSONObject(object),
          let data = try? JSONSerialization.data(withJSONObject: object, options: []),
          var str = String(data: data, encoding: .utf8) else {
        let fallback = "{\"ok\":false,\"error\":\"json_serialization_failed\"}\n"
        if toStderr {
            FileHandle.standardError.write(Data(fallback.utf8))
        } else {
            FileHandle.standardOutput.write(Data(fallback.utf8))
            fflush(stdout)
        }
        return
    }
    str.append("\n")
    if toStderr {
        FileHandle.standardError.write(Data(str.utf8))
    } else {
        FileHandle.standardOutput.write(Data(str.utf8))
        fflush(stdout)
    }
}

private func fail(_ message: String, code: Int32 = 1, extra: [String: Any] = [:]) -> Never {
    var payload: [String: Any] = ["ok": false, "error": message]
    for (k, v) in extra { payload[k] = v }
    emitJSON(payload, toStderr: true)
    exit(code)
}

// MARK: - CLI Arg Parsing

private struct ParsedArgs {
    var positionals: [String] = []
    var flags: Set<String> = []
    var options: [String: String] = [:]

    func doubleOption(_ keys: [String], default def: Double) -> Double {
        for k in keys {
            if let s = options[k], let v = Double(s) { return v }
        }
        return def
    }

    func intOption(_ keys: [String], default def: Int) -> Int {
        for k in keys {
            if let s = options[k], let v = Int(s) { return v }
        }
        return def
    }

    func stringOption(_ keys: [String]) -> String? {
        for k in keys {
            if let s = options[k] { return s }
        }
        return nil
    }

    func hasFlag(_ names: [String]) -> Bool {
        for n in names {
            if flags.contains(n) { return true }
        }
        return false
    }
}

private func parseArgs(_ raw: [String], valueFlags: Set<String>) -> ParsedArgs {
    var parsed = ParsedArgs()
    var i = 0
    while i < raw.count {
        let arg = raw[i]
        if arg == "--" {
            parsed.positionals.append(contentsOf: raw[(i + 1)...])
            break
        }
        if arg.hasPrefix("--") {
            let trimmed = String(arg.dropFirst(2))
            if let eq = trimmed.firstIndex(of: "=") {
                let k = String(trimmed[..<eq])
                let v = String(trimmed[trimmed.index(after: eq)...])
                parsed.options[k] = v
            } else if valueFlags.contains(trimmed), i + 1 < raw.count {
                parsed.options[trimmed] = raw[i + 1]
                i += 1
            } else {
                parsed.flags.insert(trimmed)
            }
        } else {
            parsed.positionals.append(arg)
        }
        i += 1
    }
    return parsed
}

// MARK: - Vision OCR Engine

private struct OCRItem {
    let text: String
    let x: Double
    let y: Double
    let w: Double
    let h: Double
    let cx: Double
    let cy: Double
    let conf: Double

    var dict: [String: Any] {
        [
            "text": text,
            "x": round2(x),
            "y": round2(y),
            "w": round2(w),
            "h": round2(h),
            "cx": round2(cx),
            "cy": round2(cy),
            "conf": round4(conf)
        ]
    }
}

private final class OCREngine {
    private let fastRequest: VNRecognizeTextRequest
    private let accurateRequest: VNRecognizeTextRequest
    private let defaultLanguages: [String]

    init(languages: [String] = defaultLangs) {
        self.defaultLanguages = languages
        self.fastRequest = Self.makeRequest(fast: true, languages: languages)
        self.accurateRequest = Self.makeRequest(fast: false, languages: languages)
    }

    private static func makeRequest(fast: Bool, languages: [String]) -> VNRecognizeTextRequest {
        let req = VNRecognizeTextRequest()
        req.recognitionLevel = fast ? .fast : .accurate
        req.usesLanguageCorrection = !fast
        req.recognitionLanguages = languages
        if #available(macOS 13.0, *) {
            req.revision = VNRecognizeTextRequestRevision3
        }
        return req
    }

    private func request(fast: Bool, languages: [String]?) -> VNRecognizeTextRequest {
        let req = fast ? fastRequest : accurateRequest
        if let languages = languages, !languages.isEmpty, req.recognitionLanguages != languages {
            req.recognitionLanguages = languages
        } else if req.recognitionLanguages != defaultLanguages && languages == nil {
            req.recognitionLanguages = defaultLanguages
        }
        return req
    }

    func warmUp(fast: Bool = true) {
        // Minimal 64x32 white buffer to pre-compile Vision/ANE graph for near-instant calls.
        let w = 64, h = 32
        var px: CVPixelBuffer?
        let attrs: [String: Any] = [
            kCVPixelBufferCGImageCompatibilityKey as String: true,
            kCVPixelBufferCGBitmapContextCompatibilityKey as String: true
        ]
        guard CVPixelBufferCreate(kCFAllocatorDefault, w, h, kCVPixelFormatType_32BGRA, attrs as CFDictionary, &px) == kCVReturnSuccess,
              let buffer = px else { return }
        CVPixelBufferLockBaseAddress(buffer, [])
        if let base = CVPixelBufferGetBaseAddress(buffer) {
            memset(base, 0xFF, CVPixelBufferGetBytesPerRow(buffer) * h)
        }
        CVPixelBufferUnlockBaseAddress(buffer, [])
        let handler = VNImageRequestHandler(cvPixelBuffer: buffer, options: [:])
        let req = request(fast: fast, languages: nil)
        try? handler.perform([req])
    }

    private func extractResult(
        from req: VNRecognizeTextRequest,
        targetW: Double,
        targetH: Double,
        fast: Bool,
        ms: Double
    ) -> [String: Any] {
        let observations = req.results ?? []
        var items: [OCRItem] = []
        items.reserveCapacity(observations.count)

        for obs in observations {
            guard let top = obs.topCandidates(1).first else { continue }
            let box = obs.boundingBox
            let x = Double(box.minX) * targetW
            let y = Double(1.0 - box.maxY) * targetH
            let w = Double(box.width) * targetW
            let h = Double(box.height) * targetH
            items.append(OCRItem(
                text: top.string,
                x: x,
                y: y,
                w: w,
                h: h,
                cx: x + w * 0.5,
                cy: y + h * 0.5,
                conf: Double(top.confidence)
            ))
        }

        // Reading order: top-to-bottom, grouping elements on the same horizontal row, left-to-right.
        items.sort { a, b in
            let rowTol = max(6.0, min(a.h, b.h) * 0.5)
            if abs(a.cy - b.cy) <= rowTol {
                return a.x < b.x
            }
            return a.cy < b.cy
        }

        let joinedText = items.map { $0.text }.joined(separator: "\n")
        return [
            "ok": true,
            "ms": ms,
            "mode": fast ? "fast" : "accurate",
            "count": items.count,
            "items": items.map { $0.dict },
            "text": joinedText
        ]
    }

    func recognize(url: URL, width: Double, height: Double, fast: Bool, languages: [String]? = nil) throws -> [String: Any] {
        let start = nowNanos()
        let req = request(fast: fast, languages: languages)
        let handler = VNImageRequestHandler(url: url, options: [:])
        try handler.perform([req])
        let ms = elapsedMs(since: start)
        return extractResult(from: req, targetW: width, targetH: height, fast: fast, ms: ms)
    }

    func recognize(data: Data, width: Double, height: Double, fast: Bool, languages: [String]? = nil) throws -> [String: Any] {
        let start = nowNanos()
        let req = request(fast: fast, languages: languages)
        let handler = VNImageRequestHandler(data: data, options: [:])
        try handler.perform([req])
        let ms = elapsedMs(since: start)
        return extractResult(from: req, targetW: width, targetH: height, fast: fast, ms: ms)
    }

    func recognize(cgImage: CGImage, width: Double, height: Double, fast: Bool, languages: [String]? = nil) throws -> [String: Any] {
        let start = nowNanos()
        let req = request(fast: fast, languages: languages)
        let handler = VNImageRequestHandler(cgImage: cgImage, options: [:])
        try handler.perform([req])
        let ms = elapsedMs(since: start)
        return extractResult(from: req, targetW: width, targetH: height, fast: fast, ms: ms)
    }

    func recognize(pixelBuffer: CVPixelBuffer, width: Double, height: Double, fast: Bool, languages: [String]? = nil) throws -> [String: Any] {
        let start = nowNanos()
        let req = request(fast: fast, languages: languages)
        let handler = VNImageRequestHandler(cvPixelBuffer: pixelBuffer, options: [:])
        try handler.perform([req])
        let ms = elapsedMs(since: start)
        return extractResult(from: req, targetW: width, targetH: height, fast: fast, ms: ms)
    }
}

// MARK: - Image Saving

private func saveJPEG(cgImage: CGImage, to path: String, quality: Double = 0.85) throws {
    let url = URL(fileURLWithPath: path)
    try FileManager.default.createDirectory(
        at: url.deletingLastPathComponent(),
        withIntermediateDirectories: true
    )
    let data = NSMutableData()
    guard let dest = CGImageDestinationCreateWithData(
        data,
        UTType.jpeg.identifier as CFString,
        1,
        nil
    ) else {
        throw NSError(domain: "iphone-vision", code: 10, userInfo: [NSLocalizedDescriptionKey: "Failed to create JPEG destination"])
    }
    let opts: [CFString: Any] = [kCGImageDestinationLossyCompressionQuality: max(0.1, min(1.0, quality))]
    CGImageDestinationAddImage(dest, cgImage, opts as CFDictionary)
    guard CGImageDestinationFinalize(dest) else {
        throw NSError(domain: "iphone-vision", code: 11, userInfo: [NSLocalizedDescriptionKey: "Failed to finalize JPEG encoding"])
    }
    try (data as Data).write(to: url, options: .atomic)
}

private func saveJPEG(pixelBuffer: CVPixelBuffer, to path: String, quality: Double = 0.85) throws {
    let ciImage = CIImage(cvPixelBuffer: pixelBuffer)
    let context = CIContext(options: [.useSoftwareRenderer: false])
    let colorSpace = CGColorSpaceCreateDeviceRGB()
    let opts: [CIImageRepresentationOption: Any] = [
        kCGImageDestinationLossyCompressionQuality as CIImageRepresentationOption: max(0.1, min(1.0, quality))
    ]
    guard let jpegData = context.jpegRepresentation(of: ciImage, colorSpace: colorSpace, options: opts) else {
        throw NSError(domain: "iphone-vision", code: 12, userInfo: [NSLocalizedDescriptionKey: "Failed to encode CVPixelBuffer as JPEG"])
    }
    let url = URL(fileURLWithPath: path)
    try FileManager.default.createDirectory(
        at: url.deletingLastPathComponent(),
        withIntermediateDirectories: true
    )
    try jpegData.write(to: url, options: .atomic)
}

// MARK: - CoreMediaIO USB Capture

private func enableCMIOScreenCaptureDevices() -> Bool {
    var prop = CMIOObjectPropertyAddress(
        mSelector: CMIOObjectPropertySelector(kCMIOHardwarePropertyAllowScreenCaptureDevices),
        mScope: CMIOObjectPropertyScope(kCMIOObjectPropertyScopeGlobal),
        mElement: CMIOObjectPropertyElement(kCMIOObjectPropertyElementMain)
    )
    var allow: UInt32 = 1
    let size = UInt32(MemoryLayout<UInt32>.size)
    let status = CMIOObjectSetPropertyData(
        CMIOObjectID(kCMIOObjectSystemObject),
        &prop,
        0,
        nil,
        size,
        &allow
    )
    return status == OSStatus(kCMIOHardwareNoError)
}

private func deviceTypeString(_ type: AVCaptureDevice.DeviceType) -> String {
    switch type {
    case .builtInWideAngleCamera: return "builtInWideAngleCamera"
    case .continuityCamera: return "continuityCamera"
    case .external: return "external"
    case .deskViewCamera: return "deskViewCamera"
    default: return type.rawValue
    }
}

private func isContinuityCamera(_ device: AVCaptureDevice) -> Bool {
    if device.deviceType == .continuityCamera || device.deviceType == .deskViewCamera {
        return true
    }
    let model = device.modelID.lowercased()
    let name = device.localizedName.lowercased()
    let isIOSModel = model.contains("iphone") || model.contains("ipad") || model.contains("ipod")
    if isIOSModel && !device.hasMediaType(.muxed) && (name.contains("camera") || name.contains("相机")) {
        return true
    }
    return false
}

private func isLikelyIOSDevice(_ device: AVCaptureDevice) -> Bool {
    let model = device.modelID.lowercased()
    let name = device.localizedName.lowercased()
    let manufacturer = device.manufacturer.lowercased()
    if model.contains("iphone") || model.contains("ipad") || model.contains("ipod") || model.contains("ios") {
        return true
    }
    if name.contains("iphone") || name.contains("ipad") || name.contains("ipod") {
        return true
    }
    if manufacturer.contains("apple") && (model.contains("screen") || device.hasMediaType(.muxed)) {
        return true
    }
    return false
}

private func isLikelyIOSScreenCapture(_ device: AVCaptureDevice) -> Bool {
    if isContinuityCamera(device) {
        return false
    }
    if device.hasMediaType(.muxed) {
        return isLikelyIOSDevice(device) || device.manufacturer.lowercased().contains("apple")
    }
    let model = device.modelID.lowercased()
    let name = device.localizedName.lowercased()
    if model.contains("screen") || name.contains("screen") {
        return true
    }
    return isLikelyIOSDevice(device)
}

private func discoverCaptureDevices() -> [AVCaptureDevice] {
    var types: [AVCaptureDevice.DeviceType] = [
        .external,
        .builtInWideAngleCamera,
        .continuityCamera
    ]
    if #available(macOS 14.0, *) {
        types.append(.deskViewCamera)
    }
    let session = AVCaptureDevice.DiscoverySession(
        deviceTypes: types,
        mediaType: nil,
        position: .unspecified
    )
    var seen = Set<String>()
    var results: [AVCaptureDevice] = []
    for d in session.devices {
        if d.hasMediaType(.video) || d.hasMediaType(.muxed) {
            if seen.insert(d.uniqueID).inserted {
                results.append(d)
            }
        }
    }
    // Also include legacy muxed enumeration if CoreMediaIO exposed a pure muxed device not returned by DiscoverySession.
    let videoSession = AVCaptureDevice.DiscoverySession(
        deviceTypes: types,
        mediaType: .muxed,
        position: .unspecified
    )
    for d in videoSession.devices {
        if seen.insert(d.uniqueID).inserted {
            results.append(d)
        }
    }
    return results
}

private final class FrameGrabber: NSObject, AVCaptureVideoDataOutputSampleBufferDelegate, @unchecked Sendable {
    private let lock = NSLock()
    private let semaphore = DispatchSemaphore(value: 0)
    private var capturedBuffer: CVPixelBuffer?
    private var hasFired = false

    func captureOutput(
        _ output: AVCaptureOutput,
        didOutput sampleBuffer: CMSampleBuffer,
        from connection: AVCaptureConnection
    ) {
        guard let pb = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }
        lock.lock()
        let shouldSignal = !hasFired
        if shouldSignal {
            hasFired = true
            capturedBuffer = pb
        }
        lock.unlock()
        if shouldSignal {
            semaphore.signal()
        }
    }

    func waitForFrame(timeoutSeconds: Double) -> CVPixelBuffer? {
        let res = semaphore.wait(timeout: .now() + max(0.1, timeoutSeconds))
        guard res == .success else { return nil }
        lock.lock()
        let buf = capturedBuffer
        lock.unlock()
        return buf
    }
}

// MARK: - iPhone Mirroring Window Discovery & Input

private struct MirrorWindowInfo {
    let pid: pid_t
    let bundleID: String
    let appName: String
    let windowID: CGWindowID
    let bounds: CGRect
    let contentBounds: CGRect
    let isOnScreen: Bool
    let layer: Int
    let title: String
}

private func findMirrorApp() -> (app: NSRunningApplication, bundleID: String)? {
    for bid in mirrorBundleIDs {
        let apps = NSRunningApplication.runningApplications(withBundleIdentifier: bid)
        if let app = apps.first {
            return (app, bid)
        }
    }
    // Fallback by localized name
    for app in NSWorkspace.shared.runningApplications {
        if let name = app.localizedName, name.lowercased().contains("iphone mirroring") {
            return (app, app.bundleIdentifier ?? "unknown")
        }
    }
    return nil
}

private func rectDict(_ rect: CGRect) -> [String: Any] {
    [
        "x": round2(Double(rect.origin.x)),
        "y": round2(Double(rect.origin.y)),
        "w": round2(Double(rect.size.width)),
        "h": round2(Double(rect.size.height))
    ]
}

private func estimateContentRect(windowBounds: CGRect, targetW: Double, targetH: Double) -> CGRect {
    let winW = Double(windowBounds.size.width)
    let winH = Double(windowBounds.size.height)
    guard winW > 0, winH > 0, targetW > 0, targetH > 0 else { return windowBounds }

    let targetAspect = targetW / targetH
    let winAspect = winW / winH

    // Standard iPhone Mirroring window has a small title bar (~28-36pt) above the phone screen.
    if winAspect < targetAspect - 0.005 {
        let expectedH = winW / targetAspect
        let excessH = winH - expectedH
        // If excess height looks like a macOS titlebar/bezel chrome, crop primarily from top.
        if excessH > 4.0 && excessH < 120.0 {
            let sidePad = 0.0
            let bottomPad = min(6.0, max(0.0, excessH - 28.0) * 0.25)
            let topPad = max(0.0, excessH - bottomPad)
            return CGRect(
                x: windowBounds.origin.x + sidePad,
                y: windowBounds.origin.y + topPad,
                width: max(1.0, winW - sidePad * 2.0),
                height: max(1.0, winH - topPad - bottomPad)
            )
        }
    }
    return windowBounds
}

private func queryMirrorWindows(targetW: Double, targetH: Double) -> (running: Bool, app: NSRunningApplication?, bundleID: String, primary: MirrorWindowInfo?, all: [MirrorWindowInfo]) {
    guard let found = findMirrorApp() else {
        return (false, nil, mirrorBundleIDs[0], nil, [])
    }
    let pid = found.app.processIdentifier
    let appName = found.app.localizedName ?? "iPhone Mirroring"
    let bundleID = found.bundleID

    let listOpt: CGWindowListOption = [.optionAll, .excludeDesktopElements]
    let rawList = (CGWindowListCopyWindowInfo(listOpt, kCGNullWindowID) as? [[String: Any]]) ?? []

    var windows: [MirrorWindowInfo] = []
    for info in rawList {
        guard let ownerPID = info[kCGWindowOwnerPID as String] as? pid_t, ownerPID == pid else { continue }
        guard let winID = info[kCGWindowNumber as String] as? CGWindowID else { continue }
        let layer = (info[kCGWindowLayer as String] as? Int) ?? 0
        let isOnScreen = (info[kCGWindowIsOnscreen as String] as? Bool) ?? false
        let title = (info[kCGWindowName as String] as? String) ?? ""
        guard let boundsDict = info[kCGWindowBounds as String] as? NSDictionary,
              let bounds = CGRect(dictionaryRepresentation: boundsDict) else { continue }
        // Ignore tiny 1x1 or zero-size helper windows
        if bounds.width < 50 || bounds.height < 50 { continue }

        let contentBounds = estimateContentRect(windowBounds: bounds, targetW: targetW, targetH: targetH)
        windows.append(MirrorWindowInfo(
            pid: pid,
            bundleID: bundleID,
            appName: appName,
            windowID: winID,
            bounds: bounds,
            contentBounds: contentBounds,
            isOnScreen: isOnScreen,
            layer: layer,
            title: title
        ))
    }

    // Prefer layer 0, on-screen, largest area
    let primary = windows.sorted { a, b in
        if (a.layer == 0) != (b.layer == 0) { return a.layer == 0 }
        if a.isOnScreen != b.isOnScreen { return a.isOnScreen }
        let areaA = a.bounds.width * a.bounds.height
        let areaB = b.bounds.width * b.bounds.height
        return areaA > areaB
    }.first

    return (true, found.app, bundleID, primary, windows)
}

private func mapIOSToScreen(x: Double, y: Double, iosW: Double, iosH: Double, contentRect: CGRect) -> CGPoint {
    guard iosW > 0, iosH > 0 else {
        return CGPoint(x: contentRect.midX, y: contentRect.midY)
    }
    let clampedX = max(0.0, min(iosW, x))
    let clampedY = max(0.0, min(iosH, y))
    let sx = Double(contentRect.origin.x) + (clampedX / iosW) * Double(contentRect.size.width)
    let sy = Double(contentRect.origin.y) + (clampedY / iosH) * Double(contentRect.size.height)
    return CGPoint(x: sx, y: sy)
}

private func postCGEvent(_ event: CGEvent, pid: pid_t, foreground: Bool) {
    if foreground {
        event.post(tap: .cghidEventTap)
    } else {
        event.postToPid(pid)
    }
}

private func keySpec(for name: String) -> (code: CGKeyCode, flags: CGEventFlags)? {
    switch name.lowercased() {
    case "home": return (18, .maskCommand)       // Cmd+1
    case "switcher", "appswitcher": return (19, .maskCommand) // Cmd+2
    case "spotlight", "search": return (20, .maskCommand)     // Cmd+3
    case "enter", "return": return (36, [])
    case "backspace", "delete": return (51, [])
    case "escape", "esc": return (53, [])
    case "tab": return (48, [])
    case "space": return (49, [])
    case "up": return (126, [])
    case "down": return (125, [])
    case "left": return (123, [])
    case "right": return (124, [])
    default: return nil
    }
}

private func postUnicodeText(_ text: String, pid: pid_t, foreground: Bool) {
    let utf16 = Array(text.utf16)
    let chunkSize = 20
    var offset = 0
    while offset < utf16.count {
        var end = min(utf16.count, offset + chunkSize)
        // Avoid splitting a UTF-16 surrogate pair (e.g., emoji or CJK Ext B) across events.
        if end < utf16.count && end > offset + 1 && UTF16.isLeadSurrogate(utf16[end - 1]) {
            end -= 1
        }
        var chunk = Array(utf16[offset..<end])
        if let down = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: true) {
            down.keyboardSetUnicodeString(stringLength: chunk.count, unicodeString: &chunk)
            postCGEvent(down, pid: pid, foreground: foreground)
        }
        usleep(4_000)
        if let up = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: false) {
            up.keyboardSetUnicodeString(stringLength: chunk.count, unicodeString: &chunk)
            postCGEvent(up, pid: pid, foreground: foreground)
        }
        usleep(8_000)
        offset = end
    }
}

// MARK: - Subcommand Handlers

private func runOCR(args: [String]) {
    let parsed = parseArgs(args, valueFlags: ["width", "height", "w", "h", "langs"])
    guard let imagePath = parsed.positionals.first else {
        fail("Usage: iphone-vision ocr <image_path> [--fast|--accurate] [--width 420 --height 912]")
    }
    let resolvedURL = URL(fileURLWithPath: imagePath)
    guard FileManager.default.fileExists(atPath: resolvedURL.path) else {
        fail("Image file not found: \(imagePath)")
    }
    let fast = parsed.hasFlag(["fast"]) && !parsed.hasFlag(["accurate"])
    let width = parsed.doubleOption(["width", "w"], default: defaultWidth)
    let height = parsed.doubleOption(["height", "h"], default: defaultHeight)
    let langs = parsed.stringOption(["langs"])?.split(separator: ",").map { String($0).trimmingCharacters(in: .whitespaces) }

    let engine = OCREngine()
    do {
        let result = try engine.recognize(url: resolvedURL, width: width, height: height, fast: fast, languages: langs)
        emitJSON(result)
    } catch {
        fail("OCR failed: \(error.localizedDescription)")
    }
}

private func runOCRDaemon(args: [String]) {
    let parsed = parseArgs(args, valueFlags: ["langs"])
    // Default skips blank-buffer warmup because Vision .accurate on macOS 27.3 can fail with
    // CRImageReaderError error 1 on a tiny blank CVPixelBuffer. Keeping VNRecognizeTextRequest
    // instances alive in RAM keeps subsequent accurate calls ~58ms and fast calls ~7-8ms.
    let doWarmup = parsed.hasFlag(["warmup"]) && !parsed.hasFlag(["no-warmup"])
    let langs = parsed.stringOption(["langs"])?.split(separator: ",").map { String($0).trimmingCharacters(in: .whitespaces) } ?? defaultLangs
    let engine = OCREngine(languages: langs)

    if doWarmup {
        engine.warmUp(fast: true)
    }

    while let line = readLine(strippingNewline: true) {
        let trimmed = line.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty { continue }

        guard let rawData = trimmed.data(using: .utf8),
              let reqObj = (try? JSONSerialization.jsonObject(with: rawData)) as? [String: Any] else {
            emitJSON(["id": NSNull(), "ok": false, "error": "invalid_json"])
            continue
        }

        let reqID: Any = reqObj["id"] ?? NSNull()
        if let cmd = reqObj["cmd"] as? String {
            if cmd == "ping" {
                emitJSON(["id": reqID, "ok": true, "pong": true])
                continue
            } else if cmd == "quit" || cmd == "exit" {
                emitJSON(["id": reqID, "ok": true, "bye": true])
                break
            }
        }

        let width = (reqObj["w"] as? NSNumber)?.doubleValue
            ?? (reqObj["width"] as? NSNumber)?.doubleValue
            ?? defaultWidth
        let height = (reqObj["h"] as? NSNumber)?.doubleValue
            ?? (reqObj["height"] as? NSNumber)?.doubleValue
            ?? defaultHeight
        let fast = (reqObj["fast"] as? Bool) ?? false
        let reqLangs = reqObj["langs"] as? [String]

        do {
            var res: [String: Any]
            if let path = reqObj["path"] as? String, !path.isEmpty {
                let url = URL(fileURLWithPath: path)
                guard FileManager.default.fileExists(atPath: url.path) else {
                    emitJSON(["id": reqID, "ok": false, "error": "file_not_found: \(path)"])
                    continue
                }
                res = try engine.recognize(url: url, width: width, height: height, fast: fast, languages: reqLangs)
            } else if let b64Raw = reqObj["b64"] as? String, !b64Raw.isEmpty {
                let cleaned: String
                if let comma = b64Raw.firstIndex(of: ","), b64Raw.hasPrefix("data:") {
                    cleaned = String(b64Raw[b64Raw.index(after: comma)...])
                } else {
                    cleaned = b64Raw
                }
                guard let imgData = Data(base64Encoded: cleaned, options: .ignoreUnknownCharacters) else {
                    emitJSON(["id": reqID, "ok": false, "error": "invalid_base64"])
                    continue
                }
                res = try engine.recognize(data: imgData, width: width, height: height, fast: fast, languages: reqLangs)
            } else {
                emitJSON(["id": reqID, "ok": false, "error": "missing_path_or_b64"])
                continue
            }
            res["id"] = reqID
            emitJSON(res)
        } catch {
            emitJSON(["id": reqID, "ok": false, "error": error.localizedDescription])
        }
    }
}

private func runUSBDevices() {
    let start = nowNanos()
    let cmioOK = enableCMIOScreenCaptureDevices()
    // Give CoreMediaIO a brief window to publish screen capture devices if just enabled.
    usleep(120_000)

    let devices = discoverCaptureDevices()
    var list: [[String: Any]] = []
    var iosCount = 0
    var iosScreenCount = 0

    for d in devices {
        let ios = isLikelyIOSDevice(d)
        let iosScreen = isLikelyIOSScreenCapture(d)
        let continuityCam = isContinuityCamera(d)
        if ios { iosCount += 1 }
        if iosScreen { iosScreenCount += 1 }
        list.append([
            "id": d.uniqueID,
            "name": d.localizedName,
            "model_id": d.modelID,
            "manufacturer": d.manufacturer,
            "type": deviceTypeString(d.deviceType),
            "has_video": d.hasMediaType(.video),
            "has_muxed": d.hasMediaType(.muxed),
            "connected": d.isConnected,
            "is_ios": ios,
            "is_ios_screen": iosScreen,
            "is_continuity_camera": continuityCam
        ])
    }

    emitJSON([
        "ok": true,
        "cmio_enabled": cmioOK,
        "devices": list,
        "count": list.count,
        "ios_count": iosCount,
        "ios_screen_count": iosScreenCount,
        "ms": elapsedMs(since: start)
    ])
}

private func runUSBCapture(args: [String]) {
    let parsed = parseArgs(args, valueFlags: ["out", "w", "h", "width", "height", "timeout", "device", "quality"])
    let totalStart = nowNanos()
    let outPath = parsed.stringOption(["out"])
    let doOCR = parsed.hasFlag(["ocr"])
    let fast = parsed.hasFlag(["fast"]) && !parsed.hasFlag(["accurate"])
    let targetW = parsed.doubleOption(["w", "width"], default: defaultWidth)
    let targetH = parsed.doubleOption(["h", "height"], default: defaultHeight)
    let timeout = parsed.doubleOption(["timeout"], default: 3.0)
    let quality = parsed.doubleOption(["quality"], default: 0.85)
    let deviceFilter = parsed.stringOption(["device"])?.lowercased()

    let cmioOK = enableCMIOScreenCaptureDevices()
    usleep(150_000)

    var devices = discoverCaptureDevices()
    if devices.isEmpty {
        usleep(250_000)
        devices = discoverCaptureDevices()
    }

    let chosen: AVCaptureDevice?
    if let filter = deviceFilter, !filter.isEmpty {
        chosen = devices.first {
            $0.uniqueID.lowercased() == filter ||
            $0.uniqueID.lowercased().contains(filter) ||
            $0.localizedName.lowercased().contains(filter)
        }
    } else {
        chosen = devices.first { isLikelyIOSScreenCapture($0) }
    }

    guard let device = chosen else {
        fail("No USB iOS screen capture device found", extra: [
            "cmio_enabled": cmioOK,
            "available_devices": devices.map { $0.localizedName }
        ])
    }

    let session = AVCaptureSession()
    session.beginConfiguration()
    guard let input = try? AVCaptureDeviceInput(device: device) else {
        fail("Failed to create AVCaptureDeviceInput for \(device.localizedName)")
    }
    guard session.canAddInput(input) else {
        fail("Cannot add capture input for \(device.localizedName)")
    }
    session.addInput(input)

    let output = AVCaptureVideoDataOutput()
    output.videoSettings = [
        kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA
    ]
    output.alwaysDiscardsLateVideoFrames = true

    let grabber = FrameGrabber()
    let queue = DispatchQueue(label: "com.iphone-agent.usb-capture", qos: .userInteractive)
    output.setSampleBufferDelegate(grabber, queue: queue)

    guard session.canAddOutput(output) else {
        fail("Cannot add AVCaptureVideoDataOutput for \(device.localizedName)")
    }
    session.addOutput(output)
    session.commitConfiguration()

    let capStart = nowNanos()
    session.startRunning()
    let pixelBuffer = grabber.waitForFrame(timeoutSeconds: timeout)
    let captureMs = elapsedMs(since: capStart)
    session.stopRunning()

    guard let pb = pixelBuffer else {
        fail("Timed out waiting for USB frame after \(timeout)s", extra: [
            "device": device.localizedName,
            "capture_ms": captureMs
        ])
    }

    let frameW = CVPixelBufferGetWidth(pb)
    let frameH = CVPixelBufferGetHeight(pb)

    var payload: [String: Any] = [
        "ok": true,
        "device": device.localizedName,
        "device_id": device.uniqueID,
        "frame_w": frameW,
        "frame_h": frameH,
        "capture_ms": captureMs
    ]

    if let outPath = outPath {
        do {
            let saveStart = nowNanos()
            try saveJPEG(pixelBuffer: pb, to: outPath, quality: quality)
            payload["out"] = outPath
            payload["save_ms"] = elapsedMs(since: saveStart)
        } catch {
            fail("Failed to save JPEG to \(outPath): \(error.localizedDescription)")
        }
    }

    if doOCR {
        let engine = OCREngine()
        do {
            let ocrRes = try engine.recognize(pixelBuffer: pb, width: targetW, height: targetH, fast: fast)
            payload["ocr_ms"] = ocrRes["ms"]
            payload["ocr_mode"] = ocrRes["mode"]
            payload["count"] = ocrRes["count"]
            payload["items"] = ocrRes["items"]
            payload["text"] = ocrRes["text"]
        } catch {
            fail("In-memory USB OCR failed: \(error.localizedDescription)")
        }
    }

    payload["ms"] = elapsedMs(since: totalStart)
    emitJSON(payload)
}

private func runMirrorStatus(args: [String]) {
    let parsed = parseArgs(args, valueFlags: ["w", "h", "width", "height"])
    let targetW = parsed.doubleOption(["w", "width"], default: defaultWidth)
    let targetH = parsed.doubleOption(["h", "height"], default: defaultHeight)

    let info = queryMirrorWindows(targetW: targetW, targetH: targetH)
    let screenPerm = CGPreflightScreenCaptureAccess()
    let axPerm = AXIsProcessTrusted()

    var payload: [String: Any] = [
        "ok": true,
        "running": info.running,
        "bundle_id": info.bundleID,
        "screen_recording_permission": screenPerm,
        "accessibility_permission": axPerm
    ]

    if let app = info.app {
        payload["pid"] = Int(app.processIdentifier)
        payload["app_name"] = app.localizedName ?? "iPhone Mirroring"
        payload["active"] = app.isActive
    } else {
        payload["pid"] = NSNull()
    }

    if let win = info.primary {
        payload["window_id"] = Int(win.windowID)
        payload["title"] = win.title
        payload["is_on_screen"] = win.isOnScreen
        payload["bounds"] = rectDict(win.bounds)
        payload["content_bounds"] = rectDict(win.contentBounds)
    } else {
        payload["window_id"] = NSNull()
        payload["bounds"] = NSNull()
        payload["content_bounds"] = NSNull()
        payload["is_on_screen"] = false
    }

    payload["windows"] = info.all.map { w in
        [
            "window_id": Int(w.windowID),
            "title": w.title,
            "layer": w.layer,
            "is_on_screen": w.isOnScreen,
            "bounds": rectDict(w.bounds)
        ] as [String: Any]
    }

    emitJSON(payload)
}

private func runMirrorCapture(args: [String]) async {
    let parsed = parseArgs(args, valueFlags: ["out", "w", "h", "width", "height", "quality"])
    let totalStart = nowNanos()
    let outPath = parsed.stringOption(["out"])
    let doOCR = parsed.hasFlag(["ocr"])
    let noCrop = parsed.hasFlag(["no-crop"])
    let fast = parsed.hasFlag(["fast"]) && !parsed.hasFlag(["accurate"])
    let targetW = parsed.doubleOption(["w", "width"], default: defaultWidth)
    let targetH = parsed.doubleOption(["h", "height"], default: defaultHeight)
    let quality = parsed.doubleOption(["quality"], default: 0.85)

    let info = queryMirrorWindows(targetW: targetW, targetH: targetH)
    guard info.running, let app = info.app else {
        fail("iPhone Mirroring is not running (checked \(mirrorBundleIDs.joined(separator: ", ")))")
    }
    guard let primary = info.primary else {
        fail("iPhone Mirroring is running (pid=\(app.processIdentifier)) but no matching window was found")
    }

    if !CGPreflightScreenCaptureAccess() {
        fail(
            "Screen Recording permission denied. Grant access in System Settings -> Privacy & Security -> Screen & System Audio Recording for your terminal/runner.",
            extra: ["permission_missing": "screen_recording"]
        )
    }

    let capStart = nowNanos()
    let content: SCShareableContent
    do {
        content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false)
    } catch {
        let nsErr = error as NSError
        if nsErr.domain == SCStreamErrorDomain && nsErr.code == -3801 {
            fail(
                "Screen Recording permission denied by TCC (SCStreamError -3801). Grant access in System Settings -> Privacy & Security -> Screen & System Audio Recording.",
                extra: ["permission_missing": "screen_recording"]
            )
        }
        fail("SCShareableContent failed: \(error.localizedDescription)")
    }

    let scWindow = content.windows.first { $0.windowID == primary.windowID }
        ?? content.windows.first {
            $0.owningApplication?.processID == app.processIdentifier &&
            $0.frame.width >= 50 && $0.frame.height >= 50
        }

    guard let window = scWindow else {
        fail("Could not locate SCWindow for iPhone Mirroring (window_id=\(primary.windowID), pid=\(app.processIdentifier))")
    }

    let filter = SCContentFilter(desktopIndependentWindow: window)
    let config = SCStreamConfiguration()
    let scale = max(1.0, Double(filter.pointPixelScale))
    config.width = max(1, Int((Double(window.frame.width) * scale).rounded()))
    config.height = max(1, Int((Double(window.frame.height) * scale).rounded()))
    config.showsCursor = false
    config.capturesAudio = false

    let rawImage: CGImage
    do {
        rawImage = try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: config)
    } catch {
        let nsErr = error as NSError
        if nsErr.domain == SCStreamErrorDomain && nsErr.code == -3801 {
            fail(
                "Screen Recording permission denied during capture (SCStreamError -3801).",
                extra: ["permission_missing": "screen_recording"]
            )
        }
        fail("SCScreenshotManager.captureImage failed: \(error.localizedDescription)")
    }
    let captureMs = elapsedMs(since: capStart)

    var finalImage = rawImage
    var cropped = false
    var cropRectDict: [String: Any]? = nil

    if !noCrop {
        let winFrame = window.frame
        let contentPt = estimateContentRect(windowBounds: winFrame, targetW: targetW, targetH: targetH)
        let dx = Double(contentPt.origin.x - winFrame.origin.x)
        let dy = Double(contentPt.origin.y - winFrame.origin.y)
        let cw = Double(contentPt.size.width)
        let ch = Double(contentPt.size.height)
        if dx > 1.0 || dy > 1.0 || abs(cw - Double(winFrame.width)) > 1.0 || abs(ch - Double(winFrame.height)) > 1.0 {
            let sx = Double(rawImage.width) / Double(winFrame.width)
            let sy = Double(rawImage.height) / Double(winFrame.height)
            let cropX = max(0.0, min(Double(rawImage.width) - 1.0, (dx * sx).rounded()))
            let cropY = max(0.0, min(Double(rawImage.height) - 1.0, (dy * sy).rounded()))
            let cropW = max(1.0, min(Double(rawImage.width) - cropX, (cw * sx).rounded()))
            let cropH = max(1.0, min(Double(rawImage.height) - cropY, (ch * sy).rounded()))
            let cropRect = CGRect(x: cropX, y: cropY, width: cropW, height: cropH)
            if let sub = rawImage.cropping(to: cropRect) {
                finalImage = sub
                cropped = true
                cropRectDict = rectDict(cropRect)
            }
        }
    }

    var payload: [String: Any] = [
        "ok": true,
        "window_id": Int(window.windowID),
        "pid": Int(app.processIdentifier),
        "bundle_id": info.bundleID,
        "capture_ms": captureMs,
        "raw_w": rawImage.width,
        "raw_h": rawImage.height,
        "frame_w": finalImage.width,
        "frame_h": finalImage.height,
        "cropped": cropped
    ]
    if let cropRectDict = cropRectDict {
        payload["crop_rect"] = cropRectDict
    }

    if let outPath = outPath {
        do {
            let saveStart = nowNanos()
            try saveJPEG(cgImage: finalImage, to: outPath, quality: quality)
            payload["out"] = outPath
            payload["save_ms"] = elapsedMs(since: saveStart)
        } catch {
            fail("Failed to save JPEG to \(outPath): \(error.localizedDescription)")
        }
    }

    if doOCR {
        let engine = OCREngine()
        do {
            let ocrRes = try engine.recognize(cgImage: finalImage, width: targetW, height: targetH, fast: fast)
            payload["ocr_ms"] = ocrRes["ms"]
            payload["ocr_mode"] = ocrRes["mode"]
            payload["count"] = ocrRes["count"]
            payload["items"] = ocrRes["items"]
            payload["text"] = ocrRes["text"]
        } catch {
            fail("In-memory mirror OCR failed: \(error.localizedDescription)")
        }
    }

    payload["ms"] = elapsedMs(since: totalStart)
    emitJSON(payload)
}

private func requireMirrorWindow(iosW: Double, iosH: Double) -> MirrorWindowInfo {
    let info = queryMirrorWindows(targetW: iosW, targetH: iosH)
    guard info.running, let _ = info.app else {
        fail("iPhone Mirroring is not running (checked \(mirrorBundleIDs.joined(separator: ", ")))")
    }
    guard let win = info.primary else {
        fail("iPhone Mirroring window not found")
    }
    return win
}

private func runMirrorCommand(args: [String]) async {
    guard let sub = args.first else {
        fail("Usage: iphone-vision mirror <status|capture|tap|swipe|scroll|type|key> ...")
    }
    let rest = Array(args.dropFirst())

    switch sub {
    case "status":
        runMirrorStatus(args: rest)

    case "capture":
        await runMirrorCapture(args: rest)

    case "tap":
        let start = nowNanos()
        let parsed = parseArgs(rest, valueFlags: ["w", "h", "width", "height"])
        guard parsed.positionals.count >= 2,
              let x = Double(parsed.positionals[0]),
              let y = Double(parsed.positionals[1]) else {
            fail("Usage: iphone-vision mirror tap <x> <y> [--w 420 --h 912] [--foreground]")
        }
        let iosW = parsed.doubleOption(["w", "width"], default: defaultWidth)
        let iosH = parsed.doubleOption(["h", "height"], default: defaultHeight)
        let fg = parsed.hasFlag(["foreground"])
        let win = requireMirrorWindow(iosW: iosW, iosH: iosH)
        let pt = mapIOSToScreen(x: x, y: y, iosW: iosW, iosH: iosH, contentRect: win.contentBounds)

        guard let down = CGEvent(mouseEventSource: nil, mouseType: .leftMouseDown, mouseCursorPosition: pt, mouseButton: .left),
              let up = CGEvent(mouseEventSource: nil, mouseType: .leftMouseUp, mouseCursorPosition: pt, mouseButton: .left) else {
            fail("Failed to create CGEvent for tap")
        }
        down.setIntegerValueField(.mouseEventClickState, value: 1)
        up.setIntegerValueField(.mouseEventClickState, value: 1)

        postCGEvent(down, pid: win.pid, foreground: fg)
        usleep(30_000)
        postCGEvent(up, pid: win.pid, foreground: fg)

        emitJSON([
            "ok": true,
            "action": "tap",
            "pid": Int(win.pid),
            "window_id": Int(win.windowID),
            "ios_xy": [round2(x), round2(y)],
            "screen_xy": [round2(Double(pt.x)), round2(Double(pt.y))],
            "foreground": fg,
            "accessibility_permission": AXIsProcessTrusted(),
            "ms": elapsedMs(since: start)
        ])

    case "swipe":
        let start = nowNanos()
        let parsed = parseArgs(rest, valueFlags: ["w", "h", "width", "height", "steps"])
        guard parsed.positionals.count >= 4,
              let x1 = Double(parsed.positionals[0]),
              let y1 = Double(parsed.positionals[1]),
              let x2 = Double(parsed.positionals[2]),
              let y2 = Double(parsed.positionals[3]) else {
            fail("Usage: iphone-vision mirror swipe <x1> <y1> <x2> <y2> [duration_ms] [--w 420 --h 912] [--steps 16] [--foreground]")
        }
        let durationMs = parsed.positionals.count >= 5 ? (Double(parsed.positionals[4]) ?? 280.0) : 280.0
        let clampedDur = max(40.0, min(5000.0, durationMs))
        let defaultSteps = max(6, min(60, Int((clampedDur / 16.0).rounded())))
        let steps = max(2, parsed.intOption(["steps"], default: defaultSteps))
        let iosW = parsed.doubleOption(["w", "width"], default: defaultWidth)
        let iosH = parsed.doubleOption(["h", "height"], default: defaultHeight)
        let fg = parsed.hasFlag(["foreground"])
        let win = requireMirrorWindow(iosW: iosW, iosH: iosH)

        let p1 = mapIOSToScreen(x: x1, y: y1, iosW: iosW, iosH: iosH, contentRect: win.contentBounds)
        let p2 = mapIOSToScreen(x: x2, y: y2, iosW: iosW, iosH: iosH, contentRect: win.contentBounds)

        guard let down = CGEvent(mouseEventSource: nil, mouseType: .leftMouseDown, mouseCursorPosition: p1, mouseButton: .left) else {
            fail("Failed to create CGEvent for swipe start")
        }
        down.setIntegerValueField(.mouseEventClickState, value: 1)
        postCGEvent(down, pid: win.pid, foreground: fg)

        let stepSleep = UInt32((clampedDur * 1000.0) / Double(steps))
        for i in 1...steps {
            usleep(stepSleep)
            let t = Double(i) / Double(steps)
            let cx = Double(p1.x) + (Double(p2.x) - Double(p1.x)) * t
            let cy = Double(p1.y) + (Double(p2.y) - Double(p1.y)) * t
            let pt = CGPoint(x: cx, y: cy)
            if let drag = CGEvent(mouseEventSource: nil, mouseType: .leftMouseDragged, mouseCursorPosition: pt, mouseButton: .left) {
                postCGEvent(drag, pid: win.pid, foreground: fg)
            }
        }
        usleep(12_000)
        if let up = CGEvent(mouseEventSource: nil, mouseType: .leftMouseUp, mouseCursorPosition: p2, mouseButton: .left) {
            up.setIntegerValueField(.mouseEventClickState, value: 1)
            postCGEvent(up, pid: win.pid, foreground: fg)
        }

        emitJSON([
            "ok": true,
            "action": "swipe",
            "pid": Int(win.pid),
            "window_id": Int(win.windowID),
            "duration_ms": round2(clampedDur),
            "steps": steps,
            "foreground": fg,
            "accessibility_permission": AXIsProcessTrusted(),
            "ms": elapsedMs(since: start)
        ])

    case "scroll":
        let start = nowNanos()
        let parsed = parseArgs(rest, valueFlags: ["w", "h", "width", "height", "x", "y"])
        guard parsed.positionals.count >= 2,
              let dx = Int32(parsed.positionals[0]),
              let dy = Int32(parsed.positionals[1]) else {
            fail("Usage: iphone-vision mirror scroll <dx> <dy> [--x 210 --y 456] [--w 420 --h 912] [--foreground]")
        }
        let iosW = parsed.doubleOption(["w", "width"], default: defaultWidth)
        let iosH = parsed.doubleOption(["h", "height"], default: defaultHeight)
        let atX = parsed.doubleOption(["x"], default: iosW * 0.5)
        let atY = parsed.doubleOption(["y"], default: iosH * 0.5)
        let fg = parsed.hasFlag(["foreground"])
        let win = requireMirrorWindow(iosW: iosW, iosH: iosH)
        let pt = mapIOSToScreen(x: atX, y: atY, iosW: iosW, iosH: iosH, contentRect: win.contentBounds)

        guard let scrollEvt = CGEvent(
            scrollWheelEvent2Source: nil,
            units: .pixel,
            wheelCount: 2,
            wheel1: dy,
            wheel2: dx,
            wheel3: 0
        ) else {
            fail("Failed to create CGEvent for scroll")
        }
        scrollEvt.location = pt
        postCGEvent(scrollEvt, pid: win.pid, foreground: fg)

        emitJSON([
            "ok": true,
            "action": "scroll",
            "pid": Int(win.pid),
            "dx": Int(dx),
            "dy": Int(dy),
            "foreground": fg,
            "accessibility_permission": AXIsProcessTrusted(),
            "ms": elapsedMs(since: start)
        ])

    case "type":
        let start = nowNanos()
        let parsed = parseArgs(rest, valueFlags: [])
        guard !parsed.positionals.isEmpty else {
            fail("Usage: iphone-vision mirror type <text> [--foreground]")
        }
        let text = parsed.positionals.joined(separator: " ")
        let fg = parsed.hasFlag(["foreground"])
        let win = requireMirrorWindow(iosW: defaultWidth, iosH: defaultHeight)
        postUnicodeText(text, pid: win.pid, foreground: fg)

        emitJSON([
            "ok": true,
            "action": "type",
            "pid": Int(win.pid),
            "length": text.count,
            "foreground": fg,
            "accessibility_permission": AXIsProcessTrusted(),
            "ms": elapsedMs(since: start)
        ])

    case "key":
        let start = nowNanos()
        let parsed = parseArgs(rest, valueFlags: [])
        guard let name = parsed.positionals.first else {
            fail("Usage: iphone-vision mirror key <home|spotlight|switcher|enter|backspace|escape|tab|space|up|down|left|right> [--foreground]")
        }
        guard let spec = keySpec(for: name) else {
            fail("Unknown key '\(name)'. Supported: home, spotlight, switcher, enter, backspace, escape, tab, space, up, down, left, right")
        }
        let fg = parsed.hasFlag(["foreground"])
        let win = requireMirrorWindow(iosW: defaultWidth, iosH: defaultHeight)

        guard let down = CGEvent(keyboardEventSource: nil, virtualKey: spec.code, keyDown: true),
              let up = CGEvent(keyboardEventSource: nil, virtualKey: spec.code, keyDown: false) else {
            fail("Failed to create CGEvent for key '\(name)'")
        }
        if !spec.flags.isEmpty {
            down.flags = spec.flags
            up.flags = spec.flags
        }
        postCGEvent(down, pid: win.pid, foreground: fg)
        usleep(20_000)
        postCGEvent(up, pid: win.pid, foreground: fg)

        emitJSON([
            "ok": true,
            "action": "key",
            "key": name.lowercased(),
            "pid": Int(win.pid),
            "foreground": fg,
            "accessibility_permission": AXIsProcessTrusted(),
            "ms": elapsedMs(since: start)
        ])

    default:
        fail("Unknown mirror subcommand '\(sub)'. Supported: status, capture, tap, swipe, scroll, type, key")
    }
}

// MARK: - Entry Point

@main
struct IPhoneVision {
    static func main() async {
        let argv = Array(CommandLine.arguments.dropFirst())
        guard let cmd = argv.first else {
            fail("Usage: iphone-vision <ocr|ocr-daemon|usb-devices|usb-capture|mirror> ...")
        }
        let rest = Array(argv.dropFirst())

        switch cmd {
        case "ocr":
            runOCR(args: rest)
        case "ocr-daemon":
            runOCRDaemon(args: rest)
        case "usb-devices":
            runUSBDevices()
        case "usb-capture":
            runUSBCapture(args: rest)
        case "mirror":
            await runMirrorCommand(args: rest)
        case "--help", "-h", "help":
            emitJSON([
                "ok": true,
                "commands": [
                    "ocr <image_path> [--fast|--accurate] [--width 420 --height 912]",
                    "ocr-daemon [--no-warmup]",
                    "usb-devices",
                    "usb-capture [--out path.jpg] [--ocr] [--fast|--accurate] [--w 420 --h 912] [--timeout 3.0]",
                    "mirror status",
                    "mirror capture [--out path.jpg] [--ocr] [--fast|--accurate] [--w 420 --h 912] [--no-crop]",
                    "mirror tap <x> <y> [--w 420 --h 912] [--foreground]",
                    "mirror swipe <x1> <y1> <x2> <y2> [duration_ms] [--w 420 --h 912] [--steps 16] [--foreground]",
                    "mirror scroll <dx> <dy> [--x 210 --y 456] [--w 420 --h 912] [--foreground]",
                    "mirror type <text> [--foreground]",
                    "mirror key <home|spotlight|switcher|enter|backspace|escape|tab|space|up|down|left|right> [--foreground]"
                ]
            ])
        default:
            fail("Unknown command '\(cmd)'. Supported: ocr, ocr-daemon, usb-devices, usb-capture, mirror")
        }
    }
}
