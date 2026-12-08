// Text recognition for Smash results screens, using macOS's built-in Vision framework.
// Usage: ocr <image> [...]   or   ocr - < image   -> one JSON line per image:
//   {"file":..,"secs":..,"items":[{"t":text,"x":..,"y":..,"w":..,"h":..,"c":confidence,"p":pass}]}
// x,y = top-left corner as fractions of the whole image, y measured from the top.
// Pass 1 reads the whole frame. Pass 2 re-reads magnified regions around the stat rows and the tag line,
// because small isolated digits ("0", "-1") are often missed at full-frame scale.
import Foundation
import Vision
import ImageIO
import CoreGraphics

// Words the recogniser should prefer: the row labels, plus the player tags the server passes as SMASH_TAGS.
let words = (ProcessInfo.processInfo.environment["SMASH_TAGS"] ?? "").split(separator: ",")
    .map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty } + ["KOs", "Falls", "SDs", "Out at"]

func recognise(_ cg: CGImage, roi: CGRect?, pass: Int) -> [[String: Any]] {
    let req = VNRecognizeTextRequest()
    req.recognitionLevel = .accurate
    req.usesLanguageCorrection = false
    req.minimumTextHeight = roi == nil ? 0.008 : 0.02
    req.customWords = words
    if let r = roi { req.regionOfInterest = r }
    do { try VNImageRequestHandler(cgImage: cg, options: [:]).perform([req]) }
    catch { warn("text recognition failed (pass \(pass)): \(error.localizedDescription)") }
    let R = roi ?? CGRect(x: 0, y: 0, width: 1, height: 1)
    var items: [[String: Any]] = []
    for o in req.results ?? [] {
        guard let c = o.topCandidates(1).first else { continue }
        let b = o.boundingBox                      // relative to the region, origin bottom-left
        let x = R.minX + b.minX * R.width, yb = R.minY + b.minY * R.height
        let w = b.width * R.width, h = b.height * R.height
        func r3(_ v: CGFloat) -> Double { (Double(v) * 1000).rounded() / 1000 }
        items.append(["t": c.string, "x": r3(x), "y": r3(1 - yb - h), "w": r3(w), "h": r3(h),
                      "c": (Double(c.confidence) * 100).rounded() / 100, "p": pass])
    }
    return items
}

func clampRect(x: Double, yTop: Double, w: Double, h: Double) -> CGRect {
    let x0 = max(0, x), y0 = max(0, yTop), x1 = min(1, x + w), y1 = min(1, yTop + h)
    return CGRect(x: x0, y: 1 - y1, width: max(0.01, x1 - x0), height: max(0.01, y1 - y0))   // to bottom-left origin
}

// ---- Cell mode -------------------------------------------------------------------------------------------
// ocr --cells '<json>' <image|->   where json = {"cells":[{"id":..,"x":..,"y":..,"w":..,"h":..}], "strips":[{x,y,w,h}]}
// (fractions of the image, y from the top). For each cell it reports the shape of the glyph found there:
// Vision does not recognise a lone "0", so a zero is detected as "one glyph with an enclosed hole".
// Strips are re-read with text recognition at high magnification (pass 4), which recovers small digits.
func analyseCell(_ cg: CGImage, x: Double, y: Double, w: Double, h: Double) -> [String: Any] {
    let W = Double(cg.width), H = Double(cg.height)
    let rect = CGRect(x: max(0, x * W), y: max(0, y * H), width: min(W, w * W), height: min(H, h * H)).integral
    guard rect.width >= 4, rect.height >= 4, let crop = cg.cropping(to: rect) else { return ["ok": false] }
    let gh = 48, gw = max(8, min(160, Int((Double(gh) * Double(rect.width) / Double(rect.height)).rounded())))
    guard let ctx = CGContext(data: nil, width: gw, height: gh, bitsPerComponent: 8, bytesPerRow: gw,
                              space: CGColorSpaceCreateDeviceGray(), bitmapInfo: CGImageAlphaInfo.none.rawValue) else { return ["ok": false] }
    ctx.interpolationQuality = .high
    ctx.draw(crop, in: CGRect(x: 0, y: 0, width: gw, height: gh))
    guard let raw = ctx.data else { return ["ok": false] }
    let px = raw.bindMemory(to: UInt8.self, capacity: gw * gh)
    // Otsu threshold: the digits are the bright class.
    var hist = [Int](repeating: 0, count: 256)
    for i in 0..<(gw * gh) { hist[Int(px[i])] += 1 }
    let total = Double(gw * gh)
    var sumAll = 0.0; for i in 0..<256 { sumAll += Double(i * hist[i]) }
    var wB = 0.0, sumB = 0.0, best = 0.0, thr = 128, lo = 255, hi = 0
    for i in 0..<256 where hist[i] > 0 { lo = min(lo, i); hi = max(hi, i) }
    for t in 0..<256 {
        wB += Double(hist[t]); if wB == 0 { continue }
        let wF = total - wB; if wF == 0 { break }
        sumB += Double(t * hist[t])
        let mB = sumB / wB, mF = (sumAll - sumB) / wF
        let v = wB * wF * (mB - mF) * (mB - mF)
        if v > best { best = v; thr = t }
    }
    var bright = [Bool](repeating: false, count: gw * gh)
    for i in 0..<(gw * gh) { bright[i] = Int(px[i]) > thr }
    // Connected bright components (8-neighbour).
    var label = [Int](repeating: 0, count: gw * gh)
    struct Comp { var n = 0, x0 = Int.max, y0 = Int.max, x1 = -1, y1 = -1, border = false }
    var comps: [Comp] = [Comp()]
    for start in 0..<(gw * gh) where bright[start] && label[start] == 0 {
        let id = comps.count; var c = Comp(); var stack = [start]; label[start] = id
        while let p = stack.popLast() {
            let cx = p % gw, cy = p / gw
            c.n += 1; c.x0 = min(c.x0, cx); c.x1 = max(c.x1, cx); c.y0 = min(c.y0, cy); c.y1 = max(c.y1, cy)
            if cx == 0 || cy == 0 || cx == gw - 1 || cy == gh - 1 { c.border = true }
            for dy in -1...1 { for dx in -1...1 {
                let nx = cx + dx, ny = cy + dy
                if nx < 0 || ny < 0 || nx >= gw || ny >= gh { continue }
                let q = ny * gw + nx
                if bright[q] && label[q] == 0 { label[q] = id; stack.append(q) }
            } }
        }
        comps.append(c)
    }
    // Glyph candidates: not touching the edge of the cell (divider lines and neighbours do), tall enough.
    let cand = comps.enumerated().filter { $0.offset > 0 && !$0.element.border && ($0.element.y1 - $0.element.y0 + 1) >= gh / 4 && $0.element.n >= 20 }
    guard let main = cand.max(by: { $0.element.n < $1.element.n }) else {
        return ["ok": true, "glyphs": 0, "contrast": hi - lo]
    }
    let m = main.element, bw = m.x1 - m.x0 + 1, bh = m.y1 - m.y0 + 1
    // Hole: dark pixels inside the glyph's box that cannot be reached from the box edge without crossing the glyph.
    var reach = [Bool](repeating: false, count: bw * bh); var stack: [Int] = []
    func isGlyph(_ gx: Int, _ gy: Int) -> Bool { label[(gy + m.y0) * gw + gx + m.x0] == main.offset }
    for gx in 0..<bw { for gy in [0, bh - 1] where !isGlyph(gx, gy) && !reach[gy * bw + gx] { reach[gy * bw + gx] = true; stack.append(gy * bw + gx) } }
    for gy in 0..<bh { for gx in [0, bw - 1] where !isGlyph(gx, gy) && !reach[gy * bw + gx] { reach[gy * bw + gx] = true; stack.append(gy * bw + gx) } }
    while let p = stack.popLast() {
        let cx = p % bw, cy = p / bw
        for (dx, dy) in [(1, 0), (-1, 0), (0, 1), (0, -1)] {
            let nx = cx + dx, ny = cy + dy
            if nx < 0 || ny < 0 || nx >= bw || ny >= bh { continue }
            if !isGlyph(nx, ny) && !reach[ny * bw + nx] { reach[ny * bw + nx] = true; stack.append(ny * bw + nx) }
        }
    }
    var hole = 0
    for gy in 0..<bh { for gx in 0..<bw where !isGlyph(gx, gy) && !reach[gy * bw + gx] { hole += 1 } }
    func r2(_ v: Double) -> Double { (v * 100).rounded() / 100 }
    return ["ok": true, "glyphs": cand.count, "hole": r2(Double(hole) / Double(bw * bh)), "aspect": r2(Double(bw) / Double(bh)),
            "height": r2(Double(bh) / Double(gh)), "fill": r2(Double(m.n) / Double(bw * bh)), "contrast": hi - lo,
            "left_glyph": cand.contains { $0.offset != main.offset && $0.element.x1 < m.x0 }]
}

// ---- Loading ---------------------------------------------------------------------------------------------
// Images are decoded with ImageIO, not AppKit: AppKit needs a window server, which a background service
// running in an account nobody is logged in to does not have (there it waits about 30 s and returns nothing).
func warn(_ msg: String) { FileHandle.standardError.write(("ocr: " + msg + "\n").data(using: .utf8)!) }

func loadImage(_ path: String) -> CGImage? {
    let src: CGImageSource?
    var bytes = -1
    if path == "-" {
        let data = FileHandle.standardInput.readDataToEndOfFile()
        bytes = data.count
        src = CGImageSourceCreateWithData(data as CFData, nil)
    } else {
        src = CGImageSourceCreateWithURL(URL(fileURLWithPath: path) as CFURL, nil)
    }
    guard let s = src, CGImageSourceGetCount(s) > 0 else {
        warn("could not open the image" + (bytes >= 0 ? " (\(bytes) bytes on stdin)" : " at \(path)")); return nil
    }
    // Decode upright (apply any EXIF rotation) and cap the long side; frames arrive at 1920.
    let opts: [CFString: Any] = [kCGImageSourceCreateThumbnailFromImageAlways: true, kCGImageSourceCreateThumbnailWithTransform: true,
                                 kCGImageSourceThumbnailMaxPixelSize: 6000, kCGImageSourceShouldCacheImmediately: true]
    guard let cg = CGImageSourceCreateThumbnailAtIndex(s, 0, opts as CFDictionary) else { warn("could not decode the image"); return nil }
    return cg
}

let argv = Array(CommandLine.arguments.dropFirst())
if argv.count == 3, argv[0] == "--cells" {
    guard let cg = loadImage(argv[2]),
          let spec = try? JSONSerialization.jsonObject(with: Data(argv[1].utf8)) as? [String: Any] else { print("{\"error\":\"load\"}"); exit(0) }
    var outCells: [[String: Any]] = [], items: [[String: Any]] = []
    for c in (spec["cells"] as? [[String: Any]]) ?? [] {
        var r = analyseCell(cg, x: c["x"] as! Double, y: c["y"] as! Double, w: c["w"] as! Double, h: c["h"] as! Double)
        r["id"] = c["id"]; outCells.append(r)
    }
    for s in (spec["strips"] as? [[String: Any]]) ?? [] {
        items += recognise(cg, roi: clampRect(x: s["x"] as! Double, yTop: s["y"] as! Double, w: s["w"] as! Double, h: s["h"] as! Double), pass: 4)
    }
    if let d = try? JSONSerialization.data(withJSONObject: ["cells": outCells, "items": items]), let s = String(data: d, encoding: .utf8) { print(s) }
    exit(0)
}

for path in CommandLine.arguments.dropFirst() {
    // "-" reads the image bytes from standard input, so a frame never has to touch the disk.
    guard let cg = loadImage(path) else {
        print("{\"file\":\"\((path as NSString).lastPathComponent)\",\"error\":\"load\"}"); continue
    }
    let t0 = Date()
    var items = recognise(cg, roi: nil, pass: 1)
    // Find the stat-row labels to locate the stats block. Row order on screen: Out at, KOs, Falls, SDs.
    var seen: [(idx: Int, y: Double, x: Double, h: Double)] = []
    for it in items {
        let t = (it["t"] as! String).lowercased().filter { $0.isLetter }
        var idx = -1
        if t.hasPrefix("outa") || t == "outat" { idx = 0 } else if t == "kos" { idx = 1 } else if t == "falls" { idx = 2 } else if t == "sds" { idx = 3 }
        if idx >= 0 { seen.append((idx, it["y"] as! Double, it["x"] as! Double, it["h"] as! Double)) }
    }
    if let a = seen.min(by: { $0.idx < $1.idx }), let b = seen.max(by: { $0.idx < $1.idx }) {
        var step = a.h * 2.0
        if b.idx > a.idx { step = (b.y - a.y) / Double(b.idx - a.idx) }
        if step > 0.004 {
            let row0 = a.y - Double(a.idx) * step           // y of the "Out at" row
            let lx = seen.map { $0.x }.min()!
            let left = lx - 0.02, total = min(1.0 - left, 0.85)
            // stats block in overlapping vertical strips, so each is magnified
            for k in 0..<4 {
                let w = total * 0.4, x = left + total * 0.2 * Double(k)
                items += recognise(cg, roi: clampRect(x: x, yTop: row0 - step * 0.9, w: w, h: step * 5.2), pass: 2)
            }
            // band above the stats where the names and tags sit
            for k in 0..<3 {
                items += recognise(cg, roi: clampRect(x: left - 0.04 + total * 0.3 * Double(k), yTop: row0 - step * 8.5, w: total * 0.45, h: step * 8.0), pass: 3)
            }
        }
    }
    let out: [String: Any] = ["file": (path as NSString).lastPathComponent, "secs": (Date().timeIntervalSince(t0) * 100).rounded() / 100, "items": items]
    if let d = try? JSONSerialization.data(withJSONObject: out), let s = String(data: d, encoding: .utf8) { print(s) }
}
