"""Make a varied set of test notices for trying DocQueue end to end.

Dates are relative to today, so deadlines are always upcoming.
Each file name says what to expect (deadline email or not, English or Hindi).

Usage:
    python scripts/make_test_notices.py            # writes to test_notices/
"""

import argparse
import os
import random
import sys
from datetime import date, timedelta

from PIL import Image, ImageDraw, ImageFilter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from make_samples import DEVANAGARI_FONTS, LATIN_FONTS, find_font  # noqa: E402

HI_MONTHS = ["जनवरी", "फरवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई", "अगस्त",
             "सितंबर", "अक्टूबर", "नवंबर", "दिसंबर"]


def en(d):
    return f"{d.day} {d.strftime('%B')}"


def hi(d):
    return f"{d.day} {HI_MONTHS[d.month - 1]}"


def notices(today):
    d = lambda n: today + timedelta(days=n)  # noqa: E731

    def d2(n):
        """At least n days ahead, with a two-digit day: Tesseract's Hindi model
        sometimes drops a lone digit, so Hindi notices avoid 1-9."""
        when = today + timedelta(days=n)
        while when.day < 10:
            when += timedelta(days=1)
        return when
    return [
        ("01_hackathon_registration", "en", "HACKATHON 2026", [
            f"Registration closes on {en(d(3))} at 11:59 PM.",
            f"The 24-hour hackathon will be held on {en(d(9))}",
            "in lab L401. Teams of up to 3 students.",
        ]),
        ("02_placement_drive", "en", "TRAINING AND PLACEMENT CELL", [
            f"Campus placement drive on {en(d(5))} at 10:00 AM",
            "in Auditorium hall. Formal dress is compulsory.",
            f"Last date to register is {d(2):%d/%m/%Y}.",
        ]),
        ("03_midsem_datesheet", "en", "MID SEMESTER DATE SHEET", [
            f"UCS531 Cloud Computing: {en(d(8))} at 9:30 AM",
            f"UCS615 Image Processing: {en(d(10))} at 9:30 AM",
            f"UCS553 Enterprise Web Applications: {en(d(12))} at 2:00 PM",
        ]),
        ("04_assignment_due", "en", "CLOUD COMPUTING LAB", [
            "Assignment 4 on SNS and DynamoDB is announced.",
            f"Submit it on the LMS by {en(d(6))} before 5 PM.",
            "Late submissions will not be accepted.",
        ]),
        ("05_holiday_notice", "en", "NOTICE", [
            f"The college will remain closed on {en(d(28))}",
            "on account of the Christmas holiday.",
            "Classes will resume the next working day.",
        ]),
        ("06_library_fine_receipt_NO_EMAIL", "en", "LIBRARY RECEIPT", [
            f"Receipt number 7731 dated {d(-1):%d.%m.%Y}.",
            "Late return fine paid: Rs 150 in cash.",
            "Thank you.",
        ]),
        ("07_mess_notice_HINDI", "hi", "छात्रावास सूचना", [
            f"मेस {hi(d2(4))} को बंद रहेगा।",
            f"मेस शुल्क जमा करने की अंतिम तिथि {hi(d2(7))} है।",
            "शुल्क: रु 3,200",
        ]),
        ("08_scholarship_HINDI", "hi", "छात्रवृत्ति सूचना", [
            "सभी छात्रों को सूचित किया जाता है कि",
            f"छात्रवृत्ति फॉर्म {hi(d2(5))} तक जमा करें।",
            "धन्यवाद।",
        ]),
    ]


def render(title, lines, number, fonts):
    title_font, body_font = find_font(fonts, 56), find_font(fonts, 36)
    ref_font = find_font(LATIN_FONTS, 30)
    img = Image.new("RGB", (1300, 700), "white")
    draw = ImageDraw.Draw(img)
    draw.rectangle([30, 30, 1270, 670], outline="black", width=3)
    draw.text((70, 60), title, fill="black", font=title_font)
    for i, line in enumerate(lines):
        draw.text((70, 190 + i * 75), line, fill="black", font=body_font)
    draw.text((70, 590), f"Reference no. {2000 + number}", fill="black", font=ref_font)
    return img


def phone_photo(img):
    """Tilt, shrink, soft focus, uneven light and speckle: a quick phone snap."""
    rng = random.Random(7)
    img = img.convert("L").rotate(3, expand=True, fillcolor=235)
    img = img.resize((760, int(760 * img.height / img.width))).filter(ImageFilter.GaussianBlur(1.0))
    shade = Image.linear_gradient("L").resize(img.size).point(lambda v: 255 - v // 4)
    img = Image.composite(img, Image.new("L", img.size, 0), shade)
    px = img.load()
    for _ in range(int(img.width * img.height * 0.012)):
        px[rng.randrange(img.width), rng.randrange(img.height)] = rng.choice([40, 200])
    return img.convert("RGB")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="test_notices")
    args = parser.parse_args()
    os.makedirs(args.out, exist_ok=True)
    today = date.today()

    items = notices(today)
    for i, (name, lang, title, lines) in enumerate(items, start=1):
        fonts = DEVANAGARI_FONTS if lang == "hi" else LATIN_FONTS
        render(title, lines, i, fonts).save(os.path.join(args.out, f"{name}.png"))

    _, _, title, lines = items[3]
    phone_photo(render(title, lines, 9, LATIN_FONTS)).save(
        os.path.join(args.out, "09_assignment_PHONE_PHOTO_low_confidence.jpg"), "JPEG", quality=30)
    print(f"Wrote {len(items) + 1} test notices to {args.out}/")


if __name__ == "__main__":
    main()
