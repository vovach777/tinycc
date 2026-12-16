# Сравнение: стандартный TinyCC (Linux x86_64) vs `astir-tcc` (`ast2ast` / ELF64-Py)

Этот документ сопоставляет классический TinyCC на Linux x86_64 с нашей веткой `ast2ast` (`astir-tcc`) на каждом этапе — от препроцессора до динамического загрузчика и модели памяти.

---

## 1. Сводная таблица подсистем

| Подсистема / этап | Стандартный TinyCC (Linux x86_64) | `astir-tcc` (`ast2ast` / ELF64-Py) |
|---|---|---|
| **Препроцессор и парсер C** | `tccpp.c` + `tccgen.c` (полный C99/C11 + GNU-расширения) | **Те же самые** `tccpp.c` + `tccgen.c` (100% нативная C-типизация, макросы, `static inline`, `({ ... })`) |
| **Сборка самого компилятора** | `./configure` + `conftest.c` + `c2str.exe` + `Makefile` | Самодостаточный `Makefile` + `tools/gen_tccdefs.py` (без `./configure` и `conftest.c`) |
| **Кодогенератор** | `x86_64-gen.c` — машинный код x86_64 в `.text`, аллокация физических регистров (`RAX..R15`, `XMM0..7`) | `astir-gen.c` — символический AST-подобный IR без регистров (`AIR\x01`), сохраняет имена локалов и структуру `if`/`while`/`for`/`do` |
| **Объектный файл (`.o`, `ET_REL`)** | ELF64 с `.text` (машинный код) + `.rela.text` (релокации) + `.symtab` | ELF64 с `.astir` (`AIR\x01`, компактнее текста ~на 40%) + `.symtab`; **без `.pycode`** (кроме Python-`.o` от `py2o.py`) |
| **Линковка (`tccelf.c`)** | Склеивает `.text`, применяет x86_64-релокации, строит PLT/GOT, `.dynsym`, `.dynamic`, `DT_NEEDED` | **Тот же `tccelf.c`** строит `.dynsym`, `.dynamic`, `DT_NEEDED`, склеивает фреймированные чанки `.astir` и в конце материализует `.pycode` в `.so` / `exe` |
| **Разделяемые библиотеки (`.so`, `ET_DYN`)** | `./tcc -shared a.o -o liba.so` → машинный код + `.dynsym` | `./astir-tcc -shared a.o -o liba.so` → `.dynsym` + `.dynamic` + `.pycode`; можно смешивать C `.o` и Python `.o` (`py2o.py`) в одном `.so` |
| **Динамический загрузчик** | Ядро Linux + `ld-linux-x86-64.so.2` (`DT_NEEDED`, `LD_LIBRARY_PATH`, `dlopen`/`dlsym`, `.init_array`/`.fini_array`) | `tools/elf_run.py` (`ElfLoader`: `DT_NEEDED`, `LD_LIBRARY_PATH`, `dlopen`/`dlsym`/`dlclose`, `__elf_init__`/`__elf_fini__`, изоляция `mod_ns`) |
| **Модель памяти** | Виртуальное адресное пространство процесса (`brk`/`mmap`) + `glibc malloc` | Единый плоский `bytearray` (`FlatMemoryFabric`: `builtin_mem`/`builtin_malloc`/`builtin_free`/`builtin_realloc`), поверх которого строятся локальные аллокаторы (`TLSFHeap` в `libpy.so` / `libpy_c.so`) |
| **Стандартная библиотека (libc/libm)** | `libc.so.6` + `libm.so.6` (системные, нативные) | `libpy.so` (167 символов из Python-модулей через `py2o.py`) **или** `libpy_c.so` (чистый C-порт через `__asm__(python)` без `py2o.py`) **или** header-only `include/libpy_asm.h` |
| **Встроенный ассемблер (`__asm__`)** | `tccasm.c` + `i386-asm.c` — AT&T x86_64 ассемблер с регистровыми ограничениями (`"a"`, `"d"`, `"r"`) | `__asm__(python)` в `astir-gen.c` — top-level, базовый и GCC extended (`%0`, `%[name]`, `%%`, многострочный dedent) для прямых Python-биндингов и макросов |
| **`goto` и метки** | Произвольный `jmp` по адресу в `.text` | Автоматический lowering forward/backward `goto` в `try/except` (`AIR_TRY_BEGIN/EXCEPT/RAISE`); `jump-into-block` отклоняется на компиляции |
| **Инспекция артефактов** | `file`, `readelf`, `nm`, `objdump -d` | `file`, `readelf`, `nm` работают **из коробки** + `tools/elf_ir.py` (декодер `.astir`/`.pccir`) и прямое чтение `.pycode` |

---

## 2. Что совпадает 1-в-1 с Linux TinyCC

- **Командная строка**: `-c`, `-o`, `-shared`, `-I`, передача `.o` и `.so` в линковку работают идентично Linux `tcc`.
- **Формат ELF64**: заголовки, секции `.symtab`, `.dynsym`, `.dynstr`, `.dynamic`, записи `DT_NEEDED` — полностью стандартные (создаются немодифицированным механизмом `tccelf.c`).
- **Семантика C-интерфейсов**: проверка типов, прототипы, `static inline` функции, препроцессорные макросы и GCC statement-expressions `({ ... })` работают ровно так же, как в Linux `tcc`.
- **Жизненный цикл `.so`**: конструкторы/деструкторы (`.init_array`/`.fini_array` ↔ `__elf_init__`/`__elf_fini__`), подсчёт ссылок `dlopen`/`dlclose`, разрешение зависимостей по `DT_NEEDED` и `LD_LIBRARY_PATH`.

---

## 3. Принципиальные отличия и преимущества `astir-tcc`

1. **Переносимость без перекомпиляции под CPU**:
   - Вместо привязки к x86_64/ARM64 бинарники `app.elf` и `lib*.so` содержат платформонезависимый бинарный IR (`.astir`) и материализованный Python (`.pycode`) внутри стандартного ELF64-контейнера.
2. **Нет «прослойки FFI» между C и Python**:
   - В классическом Linux-стеке вызов Python из C требует `libpython` + CPython C-API (`PyObject*`, refcounting, GIL).
   - В `astir-tcc` C-код материализуется в Python в том же процессе: вызов Python-библиотеки из C через `__asm__(python)` или `libpy_c.so` — это **прямой вызов функции Python** без маршалинга и без C-API.
3. **Смешанные C + Python `.so` и header-only биндинги**:
   - Можно линковать C `.o` и Python `.o` (`tools/py2o.py`) в один `.so`, либо вообще отказаться от `py2o.py` и писать Python-биндинги прямо в `.h` / `.c` через `__asm__(python)` (как в `include/libpy_asm.h` и `tools/gen_libpy_c.py`).
4. **Ограничения по сравнению с нативным Linux `tcc`**:
   - Нет произвольного `jump-into-block` `goto` (в Python невозможен переход в середину блока без state-machine; осознанно запрещён с чистой ошибкой компиляции).
   - Низкоуровневая адресная арифметика с указателями на стек (`&local`) и произвольный `longjmp`/сигналы ОС не эмулируются как нативный x86_64 стек — работа с сырой памятью идёт через единый плоский буфер `FlatMemoryFabric` (`builtin_mem` / `malloc` / `py_load_*` / `py_store_*`).
   - Выполнение идёт в интерпретаторе Python (`elf_run.py`), а не напрямую на CPU.
