# LibPy: рантайм цели Python (`py313-cpython-libpy`)

То же, чем `libtcc1` служит остальным целям: библиотека, без которой программа, собранная
`py-tcc`, не работает. Компилятор и рантайм меняются одним коммитом.

- `libpy/memops.py`, `abi.py` — интринсики памяти; `tools/pymat.py` читает их AST и
  подставляет тела на место вызовов.
- `libpy/cabi.py` — библиотека C (`@cfunc`), только ISO C, тонкий слой над модулями ниже;
- `libpy/posix.py` — POSIX (`@cfunc`): дескрипторы, файлы, каталоги, процессы, часы; заглушку для
  линковки `libpy.a` делает `tools/pycabi.py`.
- `libpy/stdio.py`, `libc.py`, `libm.py`, `alloc.py`, `process.py` — реализация.
- `libpy/include/` — заголовки.
- `tests/test_libpy.py` — тесты; их запускает и `tests/pygen/run.sh`.

Программе при запуске нужен этот каталог в `PYTHONPATH`.

Виртуальная ОС поверх LibPy (оболочка, процессы, `cc`, sqlite3, ffmpeg в одном Python) и рецепты, как собирать
ею и для неё чужие программы: [github.com/vovach777/vos.py](https://github.com/vovach777/vos.py). Её ядро берёт LibPy
и `tools/pymat.py` отсюда, из ветки `vos`.

Взято из `github.com/vovach777/libpy`, ветка `pygen-cabi`, коммит `00cb292` (22.12.2026), без
`bundle.py` и `pyelf.py`. Развивается только здесь.
