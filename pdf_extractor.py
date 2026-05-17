import io
import re

import fitz  # PyMuPDF
import pytesseract
from PIL import Image


def extract_text_from_pdf(file_path: str) -> tuple:
    """
    Extract text from PDF.
    Returns: (extracted_text, extraction_method)
    extraction_method: "digital", "ocr", or "failed"
    """

    # First try digital extraction
    try:
        doc = fitz.open(file_path)
        text_pages = []
        for page_num in range(len(doc)):
            page = doc.load_page(page_num)
            text = page.get_text()
            if text and len(text.strip()) > 100:
                text_pages.append(text)
        doc.close()

        combined_text = "\n".join(text_pages)
        combined_text = clean_extracted_text(combined_text)

        if len(combined_text.strip()) > 200:
            return combined_text, "digital"
    except Exception as e:
        print(f"Digital extraction failed: {e}")

    # OCR fallback
    try:
        doc = fitz.open(file_path)
        ocr_text_pages = []
        for page_num in range(len(doc)):
            page = doc.load_page(page_num)
            pix = page.get_pixmap()
            img_data = pix.tobytes("png")
            img = Image.open(io.BytesIO(img_data))
            text = pytesseract.image_to_string(img, lang="eng+urd")
            if text:
                ocr_text_pages.append(text)
        doc.close()

        combined_text = "\n".join(ocr_text_pages)
        combined_text = clean_extracted_text(combined_text)

        if len(combined_text.strip()) > 100:
            return combined_text, "ocr"
    except Exception as e:
        print(f"OCR extraction failed: {e}")

    return "", "failed"


def clean_extracted_text(text: str) -> str:
    """Clean extracted text"""
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"Page \d+", "", text)
    text = re.sub(r"\b\d+\s*/\s*\d+\b", "", text)
    return text.strip()


def truncate_for_api(text: str, max_words: int = 3000) -> str:
    """Truncate to max_words, keep first 70% and last 30%"""
    words = text.split()
    if len(words) <= max_words:
        return text

    first_part_len = int(max_words * 0.7)
    last_part_len = max_words - first_part_len

    first_part = words[:first_part_len]
    last_part = words[-last_part_len:]

    return " ".join(first_part) + "\n\n...[Content truncated]...\n\n" + " ".join(last_part)


def extract_metadata_from_text(text: str) -> dict:
    """Extract project name and student name from text"""
    metadata = {"project_name": "", "student_name": ""}
    lines = text.split("\n")[:20]

    for line in lines:
        line = line.strip()
        if len(line) > 100:
            continue
        if any(word in line.lower() for word in ["project title", "title:", "project:"]):
            metadata["project_name"] = line.split(":", 1)[-1].strip()
            break

    if not metadata["project_name"]:
        for line in lines:
            if 10 < len(line) < 200:
                metadata["project_name"] = line
                break

    for line in lines:
        if any(word in line.lower() for word in ["student", "name:", "submitted by"]):
            potential_name = line.split(":", 1)[-1].strip()
            if len(potential_name) < 100:
                metadata["student_name"] = potential_name
                break

    return metadata
