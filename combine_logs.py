import os

def combine_logs(source_dir, output_file):
    if not os.path.exists(source_dir):
        print(f"Error: Source directory '{source_dir}' does not exist.")
        return

    with open(output_file, 'w', encoding='utf-8') as outfile:
        outfile.write("# Development Log\n\n")

        # Get all files and sort them for consistency
        files = sorted(os.listdir(source_dir))

        for filename in files:
            file_path = os.path.join(source_dir, filename)

            # Skip directories
            if os.path.isdir(file_path):
                continue

            # Skip the output file if it happens to be in the same directory
            if filename == os.path.basename(output_file):
                continue

            print(f"Processing: {filename}")
            outfile.write(f"## File: {filename}\n\n")

            try:
                with open(file_path, 'r', encoding='utf-8') as infile:
                    content = infile.read()
                    outfile.write(content)
                    outfile.write("\n\n---\n\n")
            except Exception as e:
                outfile.write(f"[Error reading file {filename}: {e}]\n\n---\n\n")

    print(f"Successfully combined logs into '{output_file}'")

if __name__ == "__main__":
    combine_logs("Dev_Log", "development_log.md")
