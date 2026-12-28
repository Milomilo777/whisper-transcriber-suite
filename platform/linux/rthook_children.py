"""Keep PyInstaller's loader and Tk state private to the frozen process family."""


def _install_child_policy():
    import os
    import subprocess
    import sys

    # Custom hooks run before pyi_rth__tkinter overwrites these. TLS may
    # later fall back to certifi when system trust is unavailable.
    bundle = sys._MEIPASS
    paths = ("TCL_LIBRARY", "TK_LIBRARY", "SSL_CERT_FILE", "SSL_CERT_DIR",
             "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "FONTCONFIG_FILE", "FONTCONFIG_PATH")
    initial = {key: os.environ.get(key) for key in paths}

    def in_bundle(path):
        return path == bundle or path.startswith(bundle + os.sep)

    def external_env(source):
        env = os.environ.copy() if source is None else {
            os.fsdecode(key): os.fsdecode(value) for key, value in source.items()
        }
        original = env.pop("LD_LIBRARY_PATH_ORIG", None)
        if any(in_bundle(p) for p in env.get("LD_LIBRARY_PATH", "").split(":")):
            if original is None:
                env.pop("LD_LIBRARY_PATH", None)
            else:
                env["LD_LIBRARY_PATH"] = original
        # core.tls_trust points this at the system's CA file for the app's own
        # requests; other programs keep what the user started the app with.
        own_ca = env.get("REQUESTS_CA_BUNDLE") == os.environ.get("REQUESTS_CA_BUNDLE")
        for key, value in initial.items():
            if key not in env:
                continue
            if (key == "REQUESTS_CA_BUNDLE" and own_ca) or any(in_bundle(p) for p in env[key].split(":")):
                env.pop(key)
                if value is not None and not in_bundle(value):
                    env[key] = value
        for key in list(env):
            if key.startswith("_PYI_") or key in ("APPDIR", "APPIMAGE"):
                del env[key]
        return env

    # Linux webbrowser, desktop openers and tool runners all use Popen.
    # Never change os.environ around a spawn: concurrent workers and Tk
    # still need the original bundle paths, including during early startup.
    class ChildProcess(subprocess.Popen):
        def __init__(self, args, *pos, **kwargs):
            if not isinstance(args, (str, bytes, os.PathLike, list, tuple)):
                args = list(args)
            command = args if isinstance(args, (str, bytes, os.PathLike)) else args[0]
            executable = pos[1] if len(pos) > 1 else kwargs.get("executable")
            if os.fsdecode(executable or command) != sys.executable:
                # env is the eleventh positional argument in CPython 3.11.
                if len(pos) >= 10:
                    pos = (*pos[:9], external_env(pos[9]), *pos[10:])
                else:
                    kwargs["env"] = external_env(kwargs.get("env"))
            super().__init__(args, *pos, **kwargs)

    subprocess.Popen = ChildProcess


_install_child_policy()
del _install_child_policy
