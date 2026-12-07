import AppKit
import CoreGraphics

// The app icon, drawn here (nothing from the ROM, no game art): a night city under an orange glow and an open
// handheld with "CTW" on its top screen and a "make" arrow on the bottom one.  macapp.py runs
// `CTW Builder --render-iconset DIR` and turns the PNGs into AppIcon.icns with iconutil.

enum Icon {
    /// draws into a square context of side `s` (origin bottom left)
    static func draw(_ ctx: CGContext, _ s: CGFloat) {
        let space = CGColorSpace(name: CGColorSpace.sRGB)!
        func rgb(_ r: CGFloat, _ g: CGFloat, _ b: CGFloat, _ a: CGFloat = 1) -> CGColor {
            CGColor(colorSpace: space, components: [r, g, b, a])!
        }
        func rect(_ x0: CGFloat, _ y0: CGFloat, _ x1: CGFloat, _ y1: CGFloat) -> CGRect {
            CGRect(x: x0 * s, y: y0 * s, width: (x1 - x0) * s, height: (y1 - y0) * s)
        }
        func round(_ r: CGRect, _ radius: CGFloat) -> CGPath {
            CGPath(roundedRect: r, cornerWidth: radius * s, cornerHeight: radius * s, transform: nil)
        }

        // the macOS 11+ icon grid: an 824/1024 rounded square, the rest transparent (room for the shadow)
        let tile = rect(100 / 1024, 100 / 1024, 924 / 1024, 924 / 1024)
        ctx.saveGState()
        ctx.setShadow(offset: CGSize(width: 0, height: -0.012 * s), blur: 0.03 * s, color: rgb(0, 0, 0, 0.45))
        ctx.addPath(round(tile, 0.18))
        ctx.setFillColor(rgb(0.08, 0.07, 0.18))
        ctx.fillPath()
        ctx.restoreGState()

        ctx.saveGState()
        ctx.addPath(round(tile, 0.18))
        ctx.clip()
        let sky = CGGradient(colorsSpace: space, colors: [rgb(0.03, 0.04, 0.12), rgb(0.20, 0.09, 0.30)] as CFArray,
                             locations: [0, 1])!
        ctx.drawLinearGradient(sky, start: CGPoint(x: 0, y: tile.minY), end: CGPoint(x: 0, y: tile.maxY), options: [])
        let glow = CGGradient(colorsSpace: space, colors: [rgb(1.0, 0.50, 0.15, 0.75), rgb(1.0, 0.35, 0.20, 0)] as CFArray,
                              locations: [0, 1])!
        ctx.drawRadialGradient(glow, startCenter: CGPoint(x: 0.5 * s, y: 0.36 * s), startRadius: 0,
                               endCenter: CGPoint(x: 0.5 * s, y: 0.36 * s), endRadius: 0.42 * s, options: [])

        // skyline: fixed buildings, windows lit by a fixed pattern
        let towers: [(CGFloat, CGFloat, CGFloat)] = [(0.08, 0.17, 0.40), (0.16, 0.24, 0.52), (0.23, 0.30, 0.36),
                                                     (0.70, 0.77, 0.46), (0.76, 0.84, 0.58), (0.83, 0.93, 0.38)]
        for (i, t) in towers.enumerated() {
            ctx.setFillColor(rgb(0.05, 0.04, 0.11))
            ctx.fill(rect(t.0, 0.09, t.1, t.2))
            if s >= 64 {
                var y = t.2 - 0.05
                var k = i
                while y > 0.12 {
                    var x = t.0 + 0.015
                    while x + 0.018 < t.1 {
                        k = (k * 7 + 3) % 11
                        if k < 5 {
                            ctx.setFillColor(rgb(1.0, 0.75, 0.35, 0.9))
                            ctx.fill(rect(x, y, x + 0.014, y + 0.02))
                        }
                        x += 0.026
                    }
                    y -= 0.04
                }
            }
        }

        // the handheld: lower half, hinge, upper half
        let body = rgb(0.88, 0.89, 0.92)
        ctx.saveGState()
        ctx.setShadow(offset: CGSize(width: 0, height: -0.01 * s), blur: 0.025 * s, color: rgb(0, 0, 0, 0.5))
        ctx.addPath(round(rect(0.24, 0.17, 0.76, 0.47), 0.04))
        ctx.setFillColor(body)
        ctx.fillPath()
        ctx.addPath(round(rect(0.27, 0.50, 0.73, 0.83), 0.035))
        ctx.setFillColor(body)
        ctx.fillPath()
        ctx.restoreGState()
        ctx.setFillColor(rgb(0.62, 0.63, 0.68))
        ctx.fill(rect(0.30, 0.465, 0.70, 0.505))

        // top screen: orange to red, "CTW"
        let top = rect(0.31, 0.54, 0.69, 0.79)
        ctx.saveGState()
        ctx.addPath(round(top, 0.012))
        ctx.clip()
        let scr = CGGradient(colorsSpace: space, colors: [rgb(0.90, 0.20, 0.18), rgb(1.0, 0.62, 0.18)] as CFArray,
                             locations: [0, 1])!
        ctx.drawLinearGradient(scr, start: CGPoint(x: 0, y: top.minY), end: CGPoint(x: 0, y: top.maxY), options: [])
        ctx.restoreGState()
        let ns = NSGraphicsContext(cgContext: ctx, flipped: false)
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = ns
        let font = NSFont.systemFont(ofSize: 0.135 * s, weight: .black)
        let shadow = NSShadow()
        shadow.shadowColor = NSColor(white: 0, alpha: 0.35)
        shadow.shadowOffset = NSSize(width: 0, height: -0.006 * s)
        shadow.shadowBlurRadius = 0.01 * s
        let text = NSAttributedString(string: "CTW", attributes: [.font: font, .foregroundColor: NSColor.white,
                                                                  .kern: 0.004 * s, .shadow: shadow])
        let size = text.size()
        text.draw(at: NSPoint(x: top.midX - size.width / 2, y: top.midY - size.height / 2 + 0.002 * s))
        NSGraphicsContext.restoreGraphicsState()

        // bottom screen with a down arrow (make / install)
        let bottom = rect(0.36, 0.22, 0.64, 0.43)
        ctx.addPath(round(bottom, 0.01))
        ctx.setFillColor(rgb(0.10, 0.12, 0.22))
        ctx.fillPath()
        ctx.setFillColor(rgb(0.35, 0.85, 0.55))
        ctx.fill(rect(0.48, 0.31, 0.52, 0.40))
        ctx.move(to: CGPoint(x: 0.43 * s, y: 0.32 * s))
        ctx.addLine(to: CGPoint(x: 0.57 * s, y: 0.32 * s))
        ctx.addLine(to: CGPoint(x: 0.50 * s, y: 0.25 * s))
        ctx.closePath()
        ctx.fillPath()

        // d-pad and buttons
        ctx.setFillColor(rgb(0.30, 0.31, 0.36))
        ctx.fill(rect(0.275, 0.355, 0.335, 0.375))
        ctx.fill(rect(0.295, 0.335, 0.315, 0.395))
        for (x, y) in [(0.70, 0.365), (0.68, 0.385), (0.68, 0.345), (0.66, 0.365)] as [(CGFloat, CGFloat)] {
            ctx.fillEllipse(in: rect(x - 0.011, y - 0.011, x + 0.011, y + 0.011))
        }
        ctx.restoreGState()
    }

    static func png(_ px: Int) -> Data? {
        guard let ctx = CGContext(data: nil, width: px, height: px, bitsPerComponent: 8, bytesPerRow: 0,
                                  space: CGColorSpace(name: CGColorSpace.sRGB)!,
                                  bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return nil }
        ctx.interpolationQuality = .high
        draw(ctx, CGFloat(px))
        guard let img = ctx.makeImage() else { return nil }
        return NSBitmapImageRep(cgImage: img).representation(using: .png, properties: [:])
    }

    /// AppIcon.iconset: every size iconutil wants
    static func renderSet(to dir: String) -> Int32 {
        let names: [(Int, String)] = [(16, "16x16"), (32, "16x16@2x"), (32, "32x32"), (64, "32x32@2x"),
                                      (128, "128x128"), (256, "128x128@2x"), (256, "256x256"), (512, "256x256@2x"),
                                      (512, "512x512"), (1024, "512x512@2x")]
        let url = URL(fileURLWithPath: dir)
        do {
            try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
            for (px, name) in names {
                guard let data = png(px) else {
                    print("FAILED: icon \(name)")
                    return 1
                }
                try data.write(to: url.appendingPathComponent("icon_\(name).png"))
            }
        } catch {
            print("FAILED: \(error)")
            return 1
        }
        return 0
    }
}
