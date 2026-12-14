# Vendored third-party code

## `qtm_rt` — Qualisys SDK for Python, version 3.1.0 (MIT)

Source: the `qtm_rt-3.1.0-py3-none-any.whl` wheel from PyPI
(<https://pypi.org/project/qtm-rt/>, repository <https://github.com/qualisys/qualisys_python_sdk>).
Pure Python, standard library only, `Requires-Python >= 3.10`.

One change against upstream so the package can live inside the add-on (Blender extensions are
loaded as `bl_ext.<repo>.<id>` and must not rely on `sys.path`): the absolute self-imports in
`qrt.py`, `protocol.py` and `receiver.py` were rewritten as relative imports —

    from qtm_rt.packet import ...   ->   from .packet import ...

Nothing else was modified. To refresh to a newer SDK:

    pip download qtm-rt --no-deps --only-binary :all: -d /tmp/qtm
    unzip /tmp/qtm/qtm_rt-*.whl -d /tmp/qtm/x
    rm -rf vendor/qtm_rt && cp -r /tmp/qtm/x/qtm_rt vendor/qtm_rt
    cp /tmp/qtm/x/qtm_rt-*.dist-info/licenses/LICENSE vendor/qtm_rt/LICENSE
    sed -i 's/^from qtm_rt\./from ./' vendor/qtm_rt/qrt.py vendor/qtm_rt/protocol.py vendor/qtm_rt/receiver.py

then update `SDK_VERSION` in `receiver.py` and the version above.
