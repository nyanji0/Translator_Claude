import argparse
import os
import sys
from src.translator_engine import TranslationEngine

def main():
    parser = argparse.ArgumentParser(description="TRPG-Trans-Local: Full translation pipeline.")
    parser.add_argument("input", help="Path to the input file (PDF, DOCX, or TXT).")
    parser.add_argument("--output_dir", default=None, help="Directory to save the output. If not specified, outputs/ will be created in the same directory as the input file.")
    parser.add_argument("--model", default="llama3", help="Ollama model to use.")
    parser.add_argument("--glossary", default=None, help="Path to the glossary JSON.")
    parser.add_argument("--glossary-name", default=None, help="Series name for an automatically extracted glossary.")
    parser.add_argument("--glossary-model", default=None, help="Extraction model (defaults to the translation model or config).")
    parser.add_argument("--format", choices=["pdf", "docx", "md"], default="pdf")
    parser.add_argument("--retranslate-chunk", type=int, default=None, help="1-based batch number to retranslate.")

    args = parser.parse_args()

    if not os.path.exists(args.input):
        print(f"Error: Input file '{args.input}' not found.")
        return 1

    try:
        engine = TranslationEngine(ollama_model=args.model, glossary_path=args.glossary,
            glossary_name=args.glossary_name, glossary_model=args.glossary_model)
        print(f"Starting translation pipeline for: {args.input}")
        final_path = engine.translate_document(args.input, args.output_dir,
            export_to_pdf=args.format == "pdf", export_to_docx=args.format == "docx",
            force_chunk_index=args.retranslate_chunk - 1 if args.retranslate_chunk is not None else None)
        print(f"Success! Final translated document: {final_path}")
        return 0
    except (FileNotFoundError, PermissionError) as e:
        print(f"Pipeline failed (File Access Error): {e}")
        return 1
    except Exception as e:
        import traceback
        print(f"Pipeline failed (Unexpected Error): {e}\n{traceback.format_exc()}")
        return 1

if __name__ == "__main__":
    sys.exit(main())
