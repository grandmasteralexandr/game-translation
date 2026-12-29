"""Чтение архивов Ren'Py (.rpa версий 2.0, 3.0 и 3.2)."""

import io
import pickle
import zlib
from pathlib import Path, PurePosixPath

from ..config import UserError


class _SafeUnpickler(pickle.Unpickler):
    """Индекс архива состоит из простых типов; всё остальное в чужом pickle опасно."""

    def find_class(self, module, name):
        if (module, name) == ("_codecs", "encode"):
            return super().find_class(module, name)
        raise pickle.UnpicklingError(f"запрещённый тип в индексе: {module}.{name}")


class Archive:
    def __init__(self, path: Path):
        self.path = path
        with path.open("rb") as f:
            head = f.readline(256).split()
            version = head[0] if head else b""
            if version not in (b"RPA-2.0", b"RPA-3.0", b"RPA-3.2"):
                raise UserError(f"{path.name}: нестандартный архив {version[:20]!r}, нужна сторонняя утилита")
            key = 0
            for part in head[3 if version == b"RPA-3.2" else 2:]:
                key ^= int(part, 16)
            f.seek(int(head[1], 16))
            raw = zlib.decompress(f.read())
        index = _SafeUnpickler(io.BytesIO(raw), encoding="latin1").load()
        self.files: dict[str, list[tuple[int, int, bytes]]] = {}
        for name, chunks in index.items():
            name = name.decode("utf-8", "replace") if isinstance(name, bytes) else name
            name = name.replace("\\", "/")
            if PurePosixPath(name).is_absolute() or ".." in PurePosixPath(name).parts or ":" in name:
                continue
            parsed = []
            for c in chunks:
                prefix = c[2] if len(c) > 2 else b""
                prefix = prefix.encode("latin1") if isinstance(prefix, str) else prefix
                parsed.append((c[0] ^ key, c[1] ^ key, prefix))
            self.files[name] = parsed

    def read(self, name: str) -> bytes:
        out = b""
        with self.path.open("rb") as f:
            for offset, length, prefix in self.files[name]:
                f.seek(offset)
                out += prefix + f.read(length - len(prefix))
        return out
