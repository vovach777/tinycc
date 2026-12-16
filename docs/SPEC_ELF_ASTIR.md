# Спецификация формата ELF64-ASTIR (`AIR\x01`) и рантайма `elf_run.py`

Документ фиксирует внутреннее устройство пайплайна ветки `ast2ast` в `tinycc`: границы компиляции и материализации, бинарный формат секций `.astir` и `.pccir`, контракт ELF64-линковки, модель плоской памяти `FlatMemoryFabric`, правила lowering `goto` и семантику `__asm__(python)`.

---

## 1. Архитектурные инварианты

1. **Единый контейнер — стандартный ELF64** (x86-64, little-endian, `ET_REL` / `ET_DYN` / `ET_EXEC`), создаваемый нативным `tccelf.c` и читаемый стандартными `file`, `readelf`, `nm`, `objdump`.
2. **Строгая граница материализации**:
   - **Объектный файл C (`.o`, `ET_REL`)**: содержит **только** бинарный IR в секции `.astir` (или `.pccir`). Секции `.pycode` в C `.o` **нет**.
   - **Объектный файл Python (`.o`, `ET_REL` от `tools/py2o.py`)**: содержит `.pycode` + стандартную `.symtab` с экспортируемыми `STT_FUNC`/`STB_GLOBAL` символами.
   - **Разделяемая библиотека (`.so`, `ET_DYN`) и исполняемый файл (`exe`, `ET_EXEC`)**: при линковке `tccelf.c` конкатенирует все входные `.astir`-чанки (и `.pycode` из Python-`.o`), после чего `astir_materialize_to_pycode()` в `astir-gen.c` дописывает материализованный Python-код в ELF-секцию `.pycode` (`SHT_PROGBITS | SHF_ALLOC | SHF_EXECINSTR`).
3. **Zero materialized registers в `ASTIR`**: бэкенд `astir-gen.c` не аллоцирует регистры в выходном IR; локальные переменные и параметры C сохраняют исходные имена, выражения строятся символически (`sv_to_expr`), а временные снимки `_sN` создаются только при конфликте порядка побочных эффектов (`snapshot_dependent_regs`).
4. **Единый источник плоской памяти**: процесс имеет один общий `bytearray` (`FlatMemoryFabric` в загрузчике `elf_run.py`: `builtin_mem`, `builtin_malloc`, `builtin_free`, `builtin_realloc`). Локальные аллокаторы (например `TLSFHeap` в `libpy.so` / `libpy_c.so`) берут арену через `builtin_malloc(...)` и работают внутри того же линейного буфера.

---

## 2. Бинарный формат чанка (`ir_bin.h`)

Секции `.astir` и `.pccir` состоят из одного или нескольких последовательно склеенных самодостаточных чанков (благодаря фреймингу `tccelf.c` склеивает `.o`-файлы простой конкатенацией секций без перенумерации таблиц строк!):

```
Chunk :=
    magic[4]       // "AIR\x01" для .astir, "PIR\x01" для .pccir
    payload_len    // uint32 little-endian (длина strtab + records в байтах)
    str_count      // ULEB128: число строк (индексы 1..str_count; 0 = пусто/отсутствует)
    str_entry[str_count]:
        byte_len   // ULEB128
        utf8_bytes[byte_len]
    records[...]   // поток записей до конца чанка (offset == chunk_start + 8 + payload_len)
```

### Кодировка чисел
- `ULEB128`: беззнаковое переменное целое по 7 бит с флагом продолжения `0x80`.
- `SLEB128`: знаковое переменное целое (используется в `PIR\x01`).

---

## 3. Таблица записей `AIR\x01` (`.astir`)

| Тег | Имя | Поля (после 1-байтового тега) | Материализация в `.pycode` |
|---|---|---|---|
| `0x10` | `AIR_FUNC_BEGIN` | `name:uleb`, `ret_ty:uleb`, `nparams:uleb`, `[pname:uleb, pty:uleb]*nparams` | `def <name>(<p1>, ...):` (depth = 1) |
| `0x11` | `AIR_FUNC_END` | *(пусто)* | закрытие функции (`pass`, если тело пустое; depth = 0) |
| `0x12` | `AIR_MARK` | `mark_id:u8`, `[str:uleb если mark_id == 0]` | структурные маркеры `IF_COND/THEN/ELSE/END`, `WHILE_COND/BODY/END`, `FOR_COND/STEP/BODY/END`, `DO_BEGIN/COND/END`, `BREAK`, `CONTINUE` |
| `0x13` | `AIR_COND` | `expr:uleb` | сохраняет условие текущего `if`/`while`/`for`/`do` |
| `0x14` | `AIR_SET` | `name:uleb`, `ty:uleb`, `expr:uleb` | `<indent><name> = <expr>` |
| `0x15` | `AIR_CALL` | `expr:uleb` | `<indent><expr>` |
| `0x16` | `AIR_RETURN` | `expr:uleb` (`0` = `void`) | `<indent>return <expr>` или `<indent>return` |
| `0x17` | `AIR_STORE` | `ty:uleb`, `addr:uleb`, `val:uleb` | `<indent>_store(<addr>, <val>)` |
| `0x18` | `AIR_TRY_BEGIN` | *(пусто)* | `<indent>try:` (depth++) |
| `0x19` | `AIR_EXCEPT` | `exc_name:uleb` | `<indent-1>except <exc_name>:` |
| `0x1A` | `AIR_TRY_END` | *(пусто)* | закрытие блока `try/except` (depth--) |
| `0x1B` | `AIR_RAISE` | `exc_name:uleb` | `<indent>raise <exc_name>()` |
| `0x1C` | `AIR_PY_TOP` | `line:uleb` | `<line>\n` на уровне модуля (depth = 0) |
| `0x1D` | `AIR_PY_STMT` | `line:uleb` | `<indent><line>\n` внутри функции |

### Таблица предопределённых `mark_id` (`AIR_MARK`)
`1=IF_BEGIN`, `2=IF_THEN`, `3=IF_ELSE`, `4=IF_END`, `5=WHILE_BEGIN`, `6=WHILE_BODY`, `7=WHILE_END`, `8=FOR_BEGIN`, `9=FOR_COND`, `10=FOR_STEP`, `11=FOR_BODY`, `12=FOR_END`, `13=DO_BEGIN`, `14=DO_COND`, `15=DO_END`, `16=BREAK`, `17=CONTINUE`. Если `mark_id == 0`, следует индекс строки (`IF_COND`, `WHILE_COND` и др.).

---

## 4. Lowering `goto` в `try/except` (`astir_lower_gotos`)

Выполняется в `astir-gen.c` перед бинарным кодированием функции:
1. **Pass 1**: собираются все `@LABEL <name>` и глубина их структурной вложенности (`depth`).
2. **Pass 2**: каждый `@GOTO <name>` классифицируется:
   - Если у целевой метки `depth > 0` (`jump-into-block`) — жёсткая ошибка компиляции:
     `astir: jump-into-block goto '<name>' is not supported`.
   - Если `goto_line < label_line` → **forward goto** (`has_fwd = 1`).
   - Если `goto_line > label_line` → **backward goto** (`has_bwd = 1`).
3. **Pass 3 (генерация)**:
   - Для каждого `has_fwd` на входе функции открывается `AIR_TRY_BEGIN`, а в точке метки эмитится `AIR_EXCEPT _G_<name>` + `AIR_TRY_END`.
   - Для каждого `has_bwd` в точке метки открывается `while True: try:`, а в конце функции — `break / except _G_<name>: continue`.
   - Сам `@GOTO <name>` заменяется на `AIR_RAISE _G_<name>`.
   - Классы исключений `class _G_<name>(Exception): pass` автоматически генерируются материализатором перед функциями.

---

## 5. Спецификация `__asm__(python)`

### 5.1. Top-level форма (`asm_global_instr`)
```c
__asm__("python line 1\n" "python line 2\n");
```
- Выполняется на уровне файла/хедера (`decl()` в `tccgen.c`).
- Общий минимальный отступ непустых строк снимается (dedent), каждая строка пишется как `AIR_PY_TOP (0x1C)`.
- Точка с запятой `;` после `)` опциональна.

### 5.2. Inline-форма (`asm_instr`)
```c
__asm__ [volatile] ("template" [: outputs [: inputs [: clobbers]]]);
```
- **Базовая форма** (без `:`): шаблон не подвергается `%`-подстановке; оператор `%` в Python работает напрямую.
- **Расширенная форма** (с `:`):
  - Операнды outputs и inputs имеют формат `[ [name] ] "constraint" (expr)` (до 32 операндов).
  - Выражение каждого операнда форматируется через `sv_to_expr()` (для локальных переменных — их C-имя, для выражений — готовое Python-выражение).
  - В шаблоне выполняются подстановки:
    - `%0`, `%1`, … → выражение операнда с соответствующим 0-based индексом (outputs идут первыми, затем inputs).
    - `%[name]` → выражение именованного операнда.
    - `%%` → литеральный символ `%`.
  - Секция `clobbers` парсится и игнорируется (совместимость с GCC/C-макросами).
  - Перед эмитом вызывается `flush_pending_calls_except(-1)` для сохранения строгого порядка побочных эффектов.
  - После dedent каждая строка пишется как `AIR_PY_STMT (0x1D)`.

---

## 6. Контракт динамической линковки и загрузчика (`tools/elf_run.py`)

### 6.1. Порядок загрузки ELF (`ElfLoader.load_elf`)
1. Дедупликация по `os.path.realpath(path)` с подсчётом ссылок (`refcnt`).
2. Чтение `.dynamic` + `.dynstr`, рекурсивная загрузка всех `DT_NEEDED` (поиск: директория исполняемого файла → `LD_LIBRARY_PATH` → `.`).
3. Выполнение секции `.pycode` в изолированном словаре модуля `mod_ns = dict(self.ns)` (предотвращает затирание Python-builtins внутри `.so`, например `open`, `format`, `pow`, `round` в `libpy`).
4. Если модуль определил свой `__elf_init__()` — немедленный вызов конструктора.
5. Публикация символов в глобальную таблицу `self.ns`:
   - если модуль определил словарь `__elf_exports__` → публикуется только он;
   - иначе публикуются все новые символы модуля (кроме `__elf_init__`, `__elf_fini__`, `__elf_exports__`).
6. По завершении `main()` (в `try ... finally`) загрузчик вызывает `finalize_all()`, исполняя `__elf_fini__()` всех загруженных модулей в **обратном порядке загрузки** (семантика ELF `.fini_array`).

### 6.2. Встроенное окружение процесса (`ElfLoader.ns`)
Каждому модулю доступны:
- **Единая плоская память (`FlatMemoryFabric`)**:
  - `builtin_mem` (`bytearray`, начальный размер 1 МБ, автоматическое расширение ×2, адреса `[0..63]` зарезервированы под `NULL`).
  - `builtin_malloc(size) -> ptr` (выравнивание 16 байт, free-list с коалесценцией).
  - `builtin_free(ptr)`
  - `builtin_realloc(ptr, new_size) -> ptr`
- **Динамический линкер**:
  - `dlopen(path, flags=0) -> handle` (`0` при ошибке)
  - `dlsym(handle, name) -> obj | None` (`handle == 0` ищет в глобальном `self.ns`)
  - `dlclose(handle) -> 0 | -1` (декремент `refcnt`, при `0` вызывает `__elf_fini__`)
  - `dlerror() -> str | None`
- **C-касты примитивов**: `i8`, `u8`, `i16`, `u16`, `i32`, `u32`, `i64`, `u64`, `f32`, `f64`.
