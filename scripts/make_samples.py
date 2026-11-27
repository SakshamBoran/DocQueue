"""Generate sample document images for demos and the burst test.

Dates in the samples are set relative to today, so the deadlines are always
"upcoming" when you demo. Includes English notices, a receipt, and Hindi notices.

Usage:
    python scripts/make_samples.py              # 8 images (one of each) into sample_docs/
    python scripts/make_samples.py --count 50   # more images
"""

import argparse
import os
import random
from datetime import date, timedelta

from PIL import Image, ImageDraw, ImageFilter, ImageFont, features

LATIN_FONTS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "C:/Windows/Fonts/arial.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/Library/Fonts/Arial.ttf",
]
DEVANAGARI_FONTS = [
    "/usr/share/fonts/truetype/google-fonts/Poppins-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf",
    "/usr/share/fonts/truetype/lohit-devanagari/Lohit-Devanagari.ttf",
    "C:/Windows/Fonts/Nirmala.ttf",
    "C:/Windows/Fonts/Nirmala.ttc",
    "C:/Windows/Fonts/mangal.ttf",
    "/System/Library/Fonts/Supplemental/Devanagari Sangam MN.ttc",
    "/System/Library/Fonts/Kohinoor.ttc",
]

HINDI_MONTHS = ["जनवरी", "फरवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई", "अगस्त",
                "सितंबर", "अक्टूबर", "नवंबर", "दिसंबर"]


def en(d):
    return f"{d.day} {d.strftime('%B')}"


def hi(d):
    return f"{d.day} {HINDI_MONTHS[d.month - 1]}"


def documents(today):
    d = lambda n: today + timedelta(days=n)  # noqa: E731
    english = [
        ("HOSTEL NOTICE", [f"Mess timings will change to 7 PM from {en(d(2))}.",
                           f"Hostel fee must be paid by {en(d(6))}.",
                           "Contact the warden for any queries."]),
        ("LIBRARY NOTICE", ["The central library will remain open till 11 PM",
                            "during the examination week.",
                            f"Return all borrowed books before {en(d(9))}."]),
        ("EXAM CIRCULAR", [f"End semester examinations begin on {en(d(5))} at 9:30 AM.",
                           "Venue: LT-1 and LT-2. Carry your identity card.",
                           f"Last date to submit the exam form is {d(3):%d/%m/%Y}."]),
        ("CLUB ANNOUNCEMENT", [f"The coding club meets on {en(d(1))} at 5 PM",
                               "in lab L401. New members are welcome.",
                               "Bring your laptop and charger."]),
        ("FEE RECEIPT", [f"Receipt number 20481 dated {d(-4):%d.%m.%Y}.",
                         "Amount paid: Rs 45,000 by online transfer.",
                         "Thank you for your payment."]),
        ("LAB SCHEDULE", ["Cloud computing lab: Friday 1:50 PM, room L401.",
                          f"Assignment 3 on SQS and Lambda is due on {en(d(4))}.",
                          "Late submissions lose ten percent."]),
    ]
    hindi = [
        ("छात्रावास सूचना", [f"सभी छात्रों को सूचित किया जाता है कि परीक्षा {hi(d(7))} से शुरू होगी।",
                             f"फीस जमा करने की अंतिम तिथि {hi(d(4))} है।",
                             "शुल्क: रु 2,500"]),
        ("पुस्तकालय सूचना", [f"पुस्तकालय {hi(d(2))} को बंद रहेगा।",
                             f"सभी पुस्तकें {hi(d(8))} तक जमा करें।",
                             "धन्यवाद।"]),
    ]
    return english, hindi


def find_font(paths, size):
    for path in paths:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return None


def render(title, lines, number, font_paths):
    title_font, body_font = find_font(font_paths, 56), find_font(font_paths, 36)
    ref_font = find_font(LATIN_FONTS, 30) or ImageFont.load_default(size=30)
    if title_font is None:
        title_font, body_font = ImageFont.load_default(size=56), ImageFont.load_default(size=36)
    img = Image.new("RGB", (1300, 700), "white")
    draw = ImageDraw.Draw(img)
    draw.rectangle([30, 30, 1270, 670], outline="black", width=3)
    draw.text((70, 60), title, fill="black", font=title_font)
    y = 190
    for line in lines:
        draw.text((70, y), line, fill="black", font=body_font)
        y += 75
    draw.text((70, 590), f"Reference no. {1000 + number}", fill="black", font=ref_font)
    return img


def slug(title, i, lang):
    base = title.lower().replace(" ", "_") if lang == "en" else f"hindi_notice_{i % 2 + 1}"
    return f"{base}_{i + 1:03d}.png"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", type=int, default=8)
    parser.add_argument("--out", default="sample_docs")
    args = parser.parse_args()

    os.makedirs(args.out, exist_ok=True)
    english, hindi = documents(date.today())

    can_hindi = features.check("raqm") and find_font(DEVANAGARI_FONTS, 20) is not None
    if not can_hindi:
        print("Note: no Devanagari font or text shaping on this machine; making English samples only.")
        hindi = []

    pool = [(t, l, "en") for t, l in english] + [(t, l, "hi") for t, l in hindi]
    for i in range(args.count):
        title, lines, lang = pool[i % len(pool)]
        fonts = DEVANAGARI_FONTS if lang == "hi" else LATIN_FONTS
        render(title, lines, i, fonts).save(os.path.join(args.out, slug(title, i, lang)))

    # One deliberately bad "phone photo" to demo the low-confidence warning.
    title, lines = english[0]
    bad_photo(render(title, lines, 99, LATIN_FONTS)).save(
        os.path.join(args.out, "blurry_photo_hostel_notice.jpg"), "JPEG", quality=30)
    print(f"Wrote {args.count + 1} images to {args.out}/ (including one blurry photo)")


def bad_photo(img):
    """Tilt, shrink, blur and add speckle noise, like a quick phone snap."""
    rng = random.Random(2)
    img = img.convert("L").rotate(2, expand=True, fillcolor=255)
    img = img.resize((800, int(800 * img.height / img.width))).filter(ImageFilter.GaussianBlur(0.9))
    px = img.load()
    for _ in range(int(img.width * img.height * 0.01)):
        px[rng.randrange(img.width), rng.randrange(img.height)] = rng.choice([0, 90, 255])
    return img.convert("RGB")


if __name__ == "__main__":
    main()
