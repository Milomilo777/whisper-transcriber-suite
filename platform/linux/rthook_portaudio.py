"""Let sounddevice find the bundled library without host ldconfig or a compiler."""


def _use_packaged_portaudio():
    import ctypes.util
    import os
    import sys

    original = ctypes.util.find_library
    library = os.path.join(sys._MEIPASS, "libportaudio.so.2")

    def find_library(name):
        return library if name == "portaudio" else original(name)

    ctypes.util.find_library = find_library


_use_packaged_portaudio()
del _use_packaged_portaudio
