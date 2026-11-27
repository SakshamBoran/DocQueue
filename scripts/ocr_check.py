"""Quick OCR self-test: reads two sample documents and prints what the pipeline finds."""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "worker"))

from analyze import analyze  # noqa: E402
from ocr import run_ocr  # noqa: E402

for name, lang in (("exam_circular_003.png", "eng"), ("hindi_notice_1_007.png", "eng+hin")):
    result = run_ocr(os.path.join(ROOT, "sample_docs", name), lang)
    info = analyze(result["text"])
    print(f"{name}: confidence {result['confidence']}% ({result['quality']}), type {info['docType']}")
    for d in info["dates"]:
        print(f"    {d['kind']:8} {d['date']} {d['time']}")
