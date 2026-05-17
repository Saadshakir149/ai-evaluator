# ASH Awards AI Evaluation System

## System Requirements
- Python 3.10+
- Tesseract OCR (for scanned PDFs)
  - Windows: https://github.com/UB-Mannheim/tesseract/wiki
  - Mac: `brew install tesseract`
  - Linux: `sudo apt install tesseract-ocr tesseract-ocr-urd`

## Installation
```bash
pip install -r requirements.txt
cp .env.example .env
# Edit .env and add your Groq API key
python app.py
```
