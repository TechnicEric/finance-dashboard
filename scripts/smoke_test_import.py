"""Manual smoke test for the statement importer.

Usage: python scripts/smoke_test_import.py <path-to-statement.pdf>

Prints heuristic (pdf_parser) results always. If ANTHROPIC_API_KEY is set, also
prints the redacted text that would be sent to Claude and the resulting LLM
extraction, side by side for comparison against the real statement.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from parsers import llm_parser  # noqa: E402
from parsers.pdf_parser import extract_statement_lines  # noqa: E402


def main():
    """Run the heuristic (and, if configured, LLM) parser against a PDF and print results."""
    if len(sys.argv) != 2:
        print("Usage: python scripts/smoke_test_import.py <path-to-statement.pdf>")
        sys.exit(1)

    pdf_bytes = Path(sys.argv[1]).read_bytes()

    print("=== Heuristic (pdf_parser.extract_statement_lines) ===")
    for line in extract_statement_lines(pdf_bytes):
        flag = " [skip_hint]" if line["skip_hint"] else ""
        print(f"  p{line['page']:<3} {line['raw']:>12}  {line['desc']}{flag}")

    if not llm_parser.is_llm_configured():
        print("\nANTHROPIC_API_KEY not set — skipping LLM path.")
        return

    print("\n=== Redacted text sent to Claude ===")
    for page_num, text in llm_parser._extract_page_texts(pdf_bytes):
        print(f"--- PAGE {page_num} ---")
        print(text)

    print("\n=== LLM extraction (llm_parser.extract_statement_lines_llm) ===")
    try:
        for line in llm_parser.extract_statement_lines_llm(pdf_bytes):
            flag = " [skip]" if line["skip_hint"] else ""
            date = line["date"] or "----------"
            print(
                f"  p{line['page']:<3} {date}  {line['raw']:>12}  ({line['direction']:>6})  {line['desc']}{flag}  conf={line['confidence']} cat={line['category_guess']}"
            )
    except llm_parser.LLMExtractionError as e:
        print(f"  LLM extraction failed: {e}")


if __name__ == "__main__":
    main()
