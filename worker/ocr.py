"""Tesseract OCR with light image cleanup and a confidence score.

run_ocr(path, lang) returns the text plus how sure Tesseract was about it,
so the website can warn when a photo should be retaken.
"""

import pytesseract
from PIL import Image, ImageOps

SUPPORTED_LANGS = {"eng", "eng+hin"}
GOOD_CONFIDENCE = 80
FAIR_CONFIDENCE = 60


def prepare_image(img):
    """Fix phone rotation, convert to greyscale, stretch contrast, upscale small images."""
    img = ImageOps.exif_transpose(img)
    img = img.convert("L")
    img = ImageOps.autocontrast(img, cutoff=1)
    if max(img.size) < 1000:
        scale = 1000 / max(img.size)
        img = img.resize((int(img.width * scale), int(img.height * scale)))
    return img


def quality_label(confidence, low_share=0.0):
    """Combine the average word confidence with the share of uncertain words:
    a high average can hide a handful of badly read words (often the dates)."""
    if confidence is None:
        return "none"
    if confidence < FAIR_CONFIDENCE or low_share > 0.25:
        return "poor"
    if confidence < GOOD_CONFIDENCE or low_share > 0.10:
        return "fair"
    return "good"


def text_from_data(data):
    """Rebuild readable text (with line breaks) from Tesseract's word-level output."""
    lines, current_key, current = [], None, []
    last_block = None
    for i, word in enumerate(data["text"]):
        word = (word or "").strip()
        if not word:
            continue
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        if key != current_key:
            if current:
                lines.append(" ".join(current))
            if last_block is not None and data["block_num"][i] != last_block:
                lines.append("")  # blank line between text blocks
            current_key, current = key, []
            last_block = data["block_num"][i]
        current.append(word)
    if current:
        lines.append(" ".join(current))
    return "\n".join(lines).strip()


def run_ocr(path, lang="eng"):
    if lang not in SUPPORTED_LANGS:
        lang = "eng"
    with Image.open(path) as raw:
        img = prepare_image(raw)
        data = pytesseract.image_to_data(img, lang=lang, config="--psm 3",
                                         output_type=pytesseract.Output.DICT)

    text = text_from_data(data)
    scores = []
    for word, conf in zip(data["text"], data["conf"]):
        try:
            conf = float(conf)
        except (TypeError, ValueError):
            continue
        if (word or "").strip() and conf >= 0:
            scores.append(conf)

    confidence = round(sum(scores) / len(scores)) if scores else None
    low_words = sum(1 for s in scores if s < FAIR_CONFIDENCE)
    low_share = low_words / len(scores) if scores else 0.0
    return {
        "text": text,
        "confidence": confidence,
        "quality": quality_label(confidence, low_share),
        "lowConfidenceWords": low_words,
        "lang": lang,
    }
