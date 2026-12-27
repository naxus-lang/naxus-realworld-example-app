// Local macOS preview renderer. Only text arrives on stdin. No resource URLs.
import AppKit

struct Card: Decodable { let title: String; let tags: String }
let card = try JSONDecoder().decode(Card.self, from: FileHandle.standardInput.readDataToEndOfFile())
let bitmap = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: 1200, pixelsHigh: 630,
    bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
    colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: bitmap)!
let dark = NSColor(red: 0.06, green: 0.23, blue: 0.18, alpha: 1)
let mint = NSColor(red: 0.63, green: 0.9, blue: 0.77, alpha: 1)
dark.setFill()
NSRect(x: 0, y: 0, width: 1200, height: 630).fill()
mint.setFill()
NSRect(x: 0, y: 0, width: 22, height: 630).fill()
func label(_ text: String, _ y: Int, _ height: Int, _ size: CGFloat, _ color: NSColor) {
    let style = NSMutableParagraphStyle()
    style.lineBreakMode = .byWordWrapping
    (text as NSString).draw(with: NSRect(x: 90, y: y, width: 1030, height: height),
        options: [.usesLineFragmentOrigin, .truncatesLastVisibleLine],
        attributes: [.font: NSFont.systemFont(ofSize: size, weight: .semibold),
                     .foregroundColor: color, .paragraphStyle: style])
}
label("conduit", 490, 78, 52, mint)
label(card.title, 177, 275, card.title.count > 38 ? 56 : 74, .white)
label(card.tags, 50, 68, 34, mint)
NSGraphicsContext.current?.flushGraphics()
FileHandle.standardOutput.write(bitmap.representation(using: .png, properties: [:])!)
