"""Extract all text from the BMC Connect Diary PDF for analysis."""
import pdfplumber
import json
import os

PDF_PATH = r"Final updated Final Connect Diary 2021.07.07.2021 (1) (1).pdf"
OUT_DIR = os.path.join("data", "pdf_extract")
os.makedirs(OUT_DIR, exist_ok=True)

print(f"Opening: {PDF_PATH}")
with pdfplumber.open(PDF_PATH) as pdf:
    total_pages = len(pdf.pages)
    print(f"Total pages: {total_pages}")
    
    # Extract text from all pages
    all_text = []
    for i, page in enumerate(pdf.pages):
        text = page.extract_text() or ""
        tables = page.extract_tables() or []
        
        page_data = {
            "page": i + 1,
            "text": text,
            "tables": tables,
            "has_tables": len(tables) > 0
        }
        all_text.append(page_data)
        
        if (i + 1) % 20 == 0:
            print(f"  Processed {i + 1}/{total_pages} pages...")

    print(f"Done extracting {total_pages} pages.")

    # Save full extraction
    with open(os.path.join(OUT_DIR, "full_extraction.json"), "w", encoding="utf-8") as f:
        json.dump(all_text, f, ensure_ascii=False, indent=2)
    print(f"Saved full_extraction.json")

    # Save plain text version for quick reading
    with open(os.path.join(OUT_DIR, "full_text.txt"), "w", encoding="utf-8") as f:
        for page_data in all_text:
            f.write(f"\n{'='*80}\n")
            f.write(f"PAGE {page_data['page']}\n")
            f.write(f"{'='*80}\n")
            f.write(page_data["text"])
            f.write("\n")
    print(f"Saved full_text.txt")

    # Print first 5 pages for quick preview
    print("\n" + "="*80)
    print("PREVIEW - First 5 pages:")
    print("="*80)
    for page_data in all_text[:5]:
        print(f"\n--- PAGE {page_data['page']} ---")
        print(page_data["text"][:500])
        if page_data["has_tables"]:
            print(f"  [Contains {len(page_data['tables'])} table(s)]")
