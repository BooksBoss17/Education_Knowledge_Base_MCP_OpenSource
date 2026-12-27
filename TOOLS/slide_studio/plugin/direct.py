"""Internal converter for reviewed archives. No desktop or persistent library writes."""
import argparse
import json
from pathlib import Path
import sys
import tempfile


def native(source, output):
    from deck import check
    from htmlppt import read_htmlppt
    from ppt_native_stream import stream_offline
    from store import Store
    from save_as import ConversionOutput

    check(source.suffix.lower() == ".htmlppt", "请选择原生 HTMLPPT")
    with tempfile.TemporaryDirectory(prefix="keye-archive-") as folder:
        store = Store(Path(folder) / "check.sqlite")
        with store.db() as db, source.open("rb") as stream:
            db.execute("BEGIN IMMEDIATE")
            deck = read_htmlppt(stream, db=db)["deck"]
            if output is None:
                # No raw media in stdout. read_htmlppt verified every member and lock.
                types = {digest:"data:" + mime + ";base64"
                         for digest, mime in db.execute("SELECT id,mime FROM assets")}
                print(json.dumps({"deck":deck, "types":types}, ensure_ascii=True, allow_nan=False))
            else:
                check(output.suffix.lower() == ".html" and not output.exists() and not output.is_symlink(),
                      "离线 HTML 必须使用未占用的文件名")
                temp = None
                try:
                    with tempfile.NamedTemporaryFile(dir=output.parent, prefix=".keye-", delete=False) as out:
                        temp = Path(out.name)
                        digest = stream_offline(out, db, deck)
                    with ConversionOutput() as pending:
                        pending.publish(temp, output, digest)
                finally:
                    if temp is not None:
                        temp.unlink(missing_ok=True)
            db.rollback()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["convert", "render", "inspect-native"])
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if (args.command == "inspect-native") != (args.output is None):
        parser.error("--output is required for convert and render only")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    if args.command == "convert":
        from studio import convert_presentation
        convert_presentation(args.input, args.output, ppt_engine="native", ppt_mode="auto", local_video=False)
    else:
        native(args.input, args.output)


if __name__ == "__main__":
    main()
