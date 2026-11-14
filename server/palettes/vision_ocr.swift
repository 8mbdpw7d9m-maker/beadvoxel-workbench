import AppKit
import Foundation
import Vision

// Usage: xcrun swift vision_ocr.swift <image.png> [more images...]
//
// Emits one JSON object per line:
//   {"path": "...", "lines": [{"text": "...", "conf": 0.98,
//                              "box": [x, y, w, h]}]}
// `box` is Vision's normalized bounding box (origin at the bottom-left of the
// image), so sorting on -y walks the lines from top to bottom.
//
// The MARD chart cells each contain three text lines: the bold code, the same
// code in grey, and the HEX value.  Callers crop one card's text block per
// image so the observations map back to a single palette cell.

func emit(_ line: String) {
    FileHandle.standardOutput.write((line + "\n").data(using: .utf8)!)
}

for path in CommandLine.arguments.dropFirst() {
    guard
        let image = NSImage(contentsOfFile: path),
        let tiff = image.tiffRepresentation,
        let bitmap = NSBitmapImageRep(data: tiff),
        let cgImage = bitmap.cgImage
    else {
        emit("{\"path\": \"\(path)\", \"error\": \"load_failed\", \"lines\": []}")
        continue
    }

    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.usesLanguageCorrection = false
    request.recognitionLanguages = ["en-US"]

    let handler = VNImageRequestHandler(cgImage: cgImage, options: [:])
    var lines: [[String: Any]] = []
    do {
        try handler.perform([request])
        for observation in request.results ?? [] {
            guard let candidate = observation.topCandidates(1).first else { continue }
            let box = observation.boundingBox
            lines.append([
                "text": candidate.string,
                "conf": Double(candidate.confidence),
                "box": [
                    Double(box.origin.x), Double(box.origin.y),
                    Double(box.size.width), Double(box.size.height),
                ],
            ])
        }
    } catch {
        emit("{\"path\": \"\(path)\", \"error\": \"ocr_failed\", \"lines\": []}")
        continue
    }

    let payload: [String: Any] = ["path": path, "lines": lines]
    if let data = try? JSONSerialization.data(withJSONObject: payload),
       let text = String(data: data, encoding: .utf8) {
        emit(text)
    }
}
