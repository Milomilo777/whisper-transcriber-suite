"""Keep lazy imports on the original executable, including in spawned workers."""


def _pin_pyz():
    import os
    import sys

    if sys.platform not in ("darwin", "linux") or not getattr(sys, "frozen", False):
        return
    try:
        import marshal
        import zlib
        import pyimod01_archive as archive
        import pyimod02_importers as loaders

        reader = loaders.pyz_archive
        module, package, namespace = archive.PYZ_ITEM_MODULE, archive.PYZ_ITEM_PKG, archive.PYZ_ITEM_NSPKG
        base = reader._start_offset
        if (type(reader) is not archive.ZlibArchiveReader or
                reader.extract.__func__.__code__.co_varnames[:3] != ("self", "name", "raw") or
                not isinstance(base, int) or not isinstance(reader.toc, dict) or
                not all(isinstance(entry, tuple) and len(entry) == 3 for entry in reader.toc.values())):
            raise TypeError("unexpected PYZ layout")
        fd = os.open(reader._filename, os.O_RDONLY)

        # Adapted from PyInstaller (https://github.com/pyinstaller/pyinstaller) — 6.22 PYZ extraction.
        # pread has no shared cursor, even across fork. Keep fd for process lifetime.
        def extract(name, raw=False):
            kind, offset, size = reader.toc[name]
            if kind == namespace:
                return None
            try:
                data = zlib.decompress(os.pread(fd, size, base + offset))
                return marshal.loads(data) if not raw and kind in (module, package) else data
            except Exception as exc:
                sys._wts_archive_failed = True
                raise ImportError(f"Cannot read PYZ entry {name!r}") from exc

        def changed():
            try:
                return not os.path.samestat(os.fstat(fd), os.stat(reader._filename))
            except OSError:
                return True

        reader.extract = extract
        sys._wts_bundle_changed = changed
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("Cannot pin PyInstaller archive: %s", exc)


_pin_pyz()
