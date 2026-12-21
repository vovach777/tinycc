# TinyCC `ast2ast` (`astir-tcc` & `pccir-tcc`) — Руководство пользователя

Ветка `ast2ast` превращает TinyCC в полноценный C→Python ELF64-тулчейн с раздельной компиляцией (`.o`), динамическими библиотеками (`.so`, `DT_NEEDED`, `.dynsym`), единой плоской памятью (`FlatMemoryFabric`), поддержкой `goto` через `try/except` и встроенным `__asm__(python)` для написания биндингов прямо в C-файлах и хедерах.

## Содержание документации
- **`docs/README.md`** (этот файл) — быстрый старт с нуля, рецепты сборки, примеры и диагностика.
- **`docs/SPEC_ELF_ASTIR.md`** — формальная спецификация бинарных форматов `AIR\x01`/`PIR\x01`, ELF64-секций, загрузчика `elf_run.py`, `FlatMemoryFabric`, lowering `goto` и синтаксиса `__asm__(python)`.
- **`docs/TCC_LINUX_VS_ASTIR.md`** — детальное сравнение стандартного TinyCC под Linux x86_64 и нашего `astir-tcc`.

---

## 1. Сборка с нуля (без `./configure`)

```bash
git clone --branch ast2ast https://github.com/vovach777/tinycc.git
cd tinycc
make all test
```

`Makefile` сам генерирует `config.h` и `tccdefs_.h` (через `tools/gen_tccdefs.py`, байт-в-байт идентичный `c2str.exe`) и собирает два независимых бинарника:
- `./astir-tcc` (`TCC_TARGET_ASTIR`) — основной компилятор C → бинарный `AIR\x01` (`.astir`) → материализация `.pycode` при линковке `.so`/`exe`.
- `./pccir-tcc` (`TCC_TARGET_PCCIR`) — компилятор C → бинарный `PIR\x01` (`.pccir`) для бэкенда `pcc/cc2.python`.

Опциональные цели (если рядом лежит `../libpy_repo`):
```bash
make libpy.so    # сборка ELF64 libpy.so из Python-модуля tools/libpy_cabi.py (@cfunc, py2o)
make libpy.a     # сборка статического архива libpy.a
```

---

## 2. Базовый пайплайн C: `-c` → `.o` → `.so` / `exe` → `elf_run.py`

### Раздельная статическая сборка
```bash
./astir-tcc -c math.c -o math.o     # ELF64 ET_REL: содержит ТОЛЬКО .astir (без .pycode!)
./astir-tcc -c main.c -o main.o     # ELF64 ET_REL: содержит ТОЛЬКО .astir
./astir-tcc math.o main.o -o app.elf # ELF64 ET_EXEC: линкер склеивает .astir и материализует .pycode
python3 tools/elf_run.py app.elf
```

### Динамическая библиотека (`.so`) и `DT_NEEDED`
```bash
./astir-tcc -shared math.o -o libmath.so     # ELF64 ET_DYN: .dynsym + .dynamic + .pycode
./astir-tcc main.o libmath.so -o app_dyn.elf # в .dynamic записывается DT_NEEDED: [libmath.so]
LD_LIBRARY_PATH=. python3 tools/elf_run.py app_dyn.elf
```

Проверить артефакты можно стандартными Linux-утилитами:
```bash
file libmath.so app_dyn.elf
readelf -S app_dyn.elf | grep -E "astir|pycode|dynamic|dynsym"
readelf -d app_dyn.elf | grep NEEDED
readelf --dyn-syms libmath.so
```

---

## 3. Смешанные C + Python библиотеки (`tools/py2o.py`)

Python-файл можно упаковать в стандартный ELF64 `.o` и слинковать с C-объектами в один `.so`:

```python
# helper.py — использует единую плоскую память загрузчика (builtin_mem / builtin_malloc / builtin_free)
import struct as _st

def alloc_pair(a, b):
    p = builtin_malloc(8)
    _st.pack_into("<ii", builtin_mem, p, int(a), int(b))
    return p

def sum_pair(p):
    a, b = _st.unpack_from("<ii", builtin_mem, p)
    builtin_free(p)
    return a + b
```

```bash
python3 tools/py2o.py helper.py helper.o             # Python -> ELF64 ET_REL (.pycode + .symtab)
./astir-tcc -shared helper.o math.o -o libmix.so     # C + Python в одном ELF64 .so!
./astir-tcc app.o libmix.so -o app.elf
python3 tools/elf_run.py app.elf
```

---

## 4. `__asm__(python)` — биндинги прямо в C и хедерах

`astir-tcc` поддерживает три формы `__asm__` (также `asm` и `__asm`):

### 4.1. Top-level в `.h` или `.c` (импорты, хелперы модуля)
```c
__asm__("import math as _py_math");
```

### 4.2. Базовый inline без `:` (строка идёт буквально, `%` не экранируется)
```c
int s = 0;
__asm__("s = (a + b) % 100");
```

### 4.3. Расширенный GCC-синтаксис (`: outputs : inputs [: clobbers]`)
Поддерживает позиционные `%0, %1`, именованные `%[name]`, экранирование `%%` → `%`, многострочные Python-блоки (с авто-dedent) и GCC statement-expressions `({ ... })` в макросах:

```c
#include "libpy_asm.h"   /* готовый header-only набор в include/libpy_asm.h */

static inline int py_mod_abs(int a, int m) {
    int r;
    __asm__(
        "if %[x] < 0:\n"
        "    %[out] = (-%[x]) %% %[m]\n"
        "else:\n"
        "    %[out] = %[x] %% %[m]\n"
        : [out] "=r"(r)
        : [x] "r"(a), [m] "r"(m)
        : "cc"
    );
    return r;
}

#define PY_CLAMP0(x) ({ int _r; __asm__("%0 = max(0, %1)" : "=r"(_r) : "r"(x)); _r; })
```

Сборка с header-only биндингами:
```bash
./astir-tcc -Iinclude -c app.c -o app.o
./astir-tcc app.o -o app.elf
python3 tools/elf_run.py app.elf
```

---

## 5. Использование `libpy.so` и `libpy.a`

Есть два способа собрать и подключить `libpy` (аллокатор `TLSFHeap`, `Stdio`, `Libc`, `Libm` поверх единой `FlatMemoryFabric`):

| Вариант | Команда сборки | Как устроен | Экспорты в `.dynsym` | Размер |
|---|---|---|---|---|
| `libpy.so` | `make libpy.so` | Python-модуль `tools/libpy_cabi.py` (функции под `@_crt0.cfunc`) → `py2o.py` → `astir-tcc -shared` | Динамическая C-библиотека (ET_DYN) | ~16 КБ |
| `libpy.a` | `make libpy.a` | То же + `tools/tcc_ar.py rcs` | Статический архив (`-static`) | ~15 КБ |

Пример C-программы с `libpy.so` и `include/libpy_asm.h`:
```c
#include "libpy_asm.h"

long malloc(long n);
void free(long p);
int putchar(int c);
double sqrt(double x);

int main(void) {
    long p = malloc(32);
    py_store_i32(p, 42);
    int v = py_load_i32(p);
    free(p);
    putchar(79); putchar(75); putchar(10); /* OK\n */
    return v + (int)PY_FLOOR(sqrt(16.0));  /* 46 */
}
```
```bash
make libpy.so
./astir-tcc -Iinclude -c demo.c -o demo.o
./astir-tcc demo.o libpy.so -o demo.elf
LD_LIBRARY_PATH=. python3 tools/elf_run.py demo.elf
```

---

## 6. Поддержка `goto`

Поддерживаются все структурируемые `goto` (вперёд — cleanup/error-exit; назад — циклы/retry) через автоматический lowering в `try/except` в `astir-gen.c`:
- Переход внутрь вложенного блока (`jump-into-block`, например прыжок в середину `if`/`while`) отклоняется на этапе компиляции с диагностикой:
  `astir: jump-into-block goto '<label>' is not supported`.
- Стендовый тест: `tools/test_goto.c`.

---

## 7. Инспекция и отладка

```bash
# Декодировать бинарную секцию .astir или .pccir из .o / .so / .elf в читаемый текст
python3 tools/elf_ir.py app.o

# Посмотреть материализованный Python-код из .so или .elf
python3 -c 'import sys; sys.path.insert(0,"tools"); from elf_ir import read_elf64_sections; print(read_elf64_sections(open("app.elf","rb").read())[".pycode"].decode())'

# Запустить полный набор интеграционных тестов
make test
```

## 8. Карта ключевых файлов

- `astir-gen.c` — генератор `ASTIR` без регистров, lowering `goto` → `try/except`, парсер `__asm__(python)`, бинарный кодер `AIR\x01` и встроенный C-материализатор `.astir` → `.pycode`.
- `astir-link.c` — заглушки неиспользуемых подсистем (отладка/x86-релокации) для `TCC_TARGET_ASTIR`.
- `ir_bin.h` — общий фреймер LEB128 + таблица строк (`[magic4][u32 len][strtab][records]`) для `.astir` и `.pccir`.
- `tccelf.c` — стандартный ELF64-линкер TinyCC (включён `-shared` / `.dynsym` / `.dynamic` / `DT_NEEDED` для `ASTIR`).
- `include/libpy_asm.h` — header-only Python-биндинги через `__asm__(python)`.
- `tools/elf_run.py` — ELF64-загрузчик с `FlatMemoryFabric`, `DT_NEEDED`, `dlopen`/`dlsym`/`dlclose`, изоляцией `mod_ns` и `__elf_init__`/`__elf_fini__`.
- `tools/py2o.py` — упаковщик `.py` → ELF64 `ET_REL` `.o` (`.pycode` + `.symtab`).
- `tools/libpy_cabi.py` — libc целевой платформы: тонкий слой над рантаймом LibPy, по одной функции Python под `@_crt0.cfunc` на каждую функцию C; без C и без `__asm__`.
- `tools/gen_libpy.py` — сборщик `libpy.so` / `libpy.a` из `tools/libpy_cabi.py` (`py2o.py` → `astir-tcc -shared` / `tcc_ar.py`).
- Память и её типизированные вьюхи принадлежат LibPy (`libpy/memops.py`): интринсики `ld_*`/`st_*`/`ldu_*`/`stu_*` объявлены там с `@intrinsic(..., mode="inline")`. LibPy публикует таблицу их тел (`libpy.abi.abi_text()`), `gen_libpy.py` кладёт её в секцию `.pyabi` библиотеки, а материализатор ASTIR при линковке подставляет тела вместо вызовов (`-fno-astir-inline` — оставить вызовы). Программа помечается `__pyabi__ = '<hash>'`; `elf_run.py` отказывается запускать её с LibPy с другими интринсиками.
- `tools/elf_ir.py` — ридер ELF64-секций и декодер `AIR\x01`/`PIR\x01`.
- `tools/test_elf_ir.py` — сквозной тест-сьют (`make test`).
