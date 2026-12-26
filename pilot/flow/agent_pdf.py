"""Local PDF text worker. No Django imports, credentials or user-supplied paths."""

import io
import json
import sys

MAX_PAGES = 24
MAX_PDF = 12 * 1024 * 1024
MAX_CONTENT = 2 * 1024 * 1024
MAX_CHARS = 4200


def preview(raw):
    from pypdf import PdfReader, apply_configuration

    with apply_configuration(
        maximum_declared_stream_length=MAX_PDF,
        array_based_stream_maximum_output_length=MAX_CONTENT,
        zlib_maximum_output_length=MAX_CONTENT,
        zlib_maximum_recovery_input_length=0,
        lzw_maximum_output_length=MAX_CONTENT,
        run_length_maximum_output_length=MAX_CONTENT,
        ascii85_maximum_output_length=MAX_CONTENT,
        brotli_maximum_output_length=MAX_CONTENT,
        jbig2_maximum_output_length=0,
        jbig2dec_binary=None,
        image_maximum_buffer_size=MAX_CONTENT,
        stream_decoding_work_maximum_length=MAX_CONTENT * 2,
        stream_parsing_work_maximum_count=150_000,
        xform_maximum_invocations_per_extraction=100,
        page_tree_maximum_entries=1500,
        page_tree_maximum_page_entries=12000,
    ):
        reader = PdfReader(io.BytesIO(raw), strict=True, xref_stream_maximum_entries=100_000)
        if reader.is_encrypted:
            return [], True
        count = len(reader.pages)
        parts, remaining, budget = [], MAX_CHARS, MAX_CONTENT
        partial = count > MAX_PAGES
        for i in range(min(MAX_PAGES, count)):
            page = reader.pages[i]
            # Bound aggregate page content before layout and font processing.
            contents = page.get_contents()
            if contents is None:
                partial = True
                continue
            budget -= len(contents.get_data())
            if budget < 0:
                partial = True
                break
            text = page.extract_text().strip()
            if not text or "\ufffd" in text or "\x00" in text:
                partial = True
                continue
            parts.append((f"第 {i + 1} 页", text[:remaining]))
            remaining -= len(text)
            if remaining <= 0:
                partial = partial or remaining < 0 or i + 1 < count
                break
        return parts, partial


if __name__ == "__main__":
    if sys.platform.startswith("linux"):
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (256 * 1024**2,) * 2)
    source = sys.stdin.buffer.read(MAX_PDF + 1)
    if len(source) > MAX_PDF or not source.startswith(b"%PDF-"):
        sys.exit(1)
    sys.stdout.buffer.write(json.dumps(preview(source), ensure_ascii=False).encode())
