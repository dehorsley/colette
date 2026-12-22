"""Reading and writing the text files in a working directory.

Files are always written as UTF-8, so that a directory can be moved between
computers. The computer's own default encoding isn't suitable for that: on
Windows it is usually a legacy one that can't represent every character.
"""

import codecs
import io
import locale
from os import PathLike
from pathlib import Path


def read_text(path: PathLike) -> str:
    """Read a text file as UTF-8, with or without a byte order mark.

    Falls back to this computer's default encoding, for files saved by a
    spreadsheet or by a version of Colette that used it.
    """
    path = Path(path)
    data = path.read_bytes()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = data.decode(locale.getpreferredencoding(False))
        except UnicodeDecodeError as e:
            raise ValueError(
                f"{path} isn't in an encoding this computer recognises. "
                "Open it in the program that made it and save it as UTF-8."
            ) from e
    # translate line endings, as opening the file in text mode would
    return io.StringIO(text, newline=None).read()


def write_text(path: PathLike, text: str, newline: str | None = None):
    """Write a text file as UTF-8.

    CSV files with accents or other non-ASCII characters start with a byte order
    mark, because without it Excel would show those characters garbled.
    """
    path = Path(path)
    if path.suffix.lower() == ".csv" and not text.isascii():
        text = codecs.BOM_UTF8.decode("utf-8") + text
    path.write_text(text, encoding="utf-8", newline=newline)
