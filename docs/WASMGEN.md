# wasmgen: wasm-материализатор для pygen

Материализатор `wasm` — двойник `tools/pymat.py`: тот же вход (ELF с IR от `py-tcc`, то есть
от `py-gen.c`), та же семантика C (`docs/PYGEN.md`), тот же разбор IR (`pymat.read_elf`,
`pymat.parse_ir`), но результат — модуль WebAssembly, а не модуль Python.

| слой | что | где |
|---|---|---|
| компилятор | tcc + `py-gen.c`: C → IR в секции `.text` ELF `EM_PYGEN` | этот репозиторий, `./py-tcc` |
| материализатор | Python (только stdlib): IR → байты wasm | `tools/wasmmat.py` |
| библиотека C | C, компилируется `py-tcc` и линкуется в программу: память, строки, malloc, printf, stdio, getopt | `lib/wasm/wasm_libc.c` |
| хозяин для node | JavaScript (stdlib node): файлы, время, процесс, атомики, setjmp-активации | `tools/wasmhost.js` |
| рантайм-обёртка (второй судья) | Python + `wasmtime`: загрузить модуль, вызвать функции | `tools/wasmpy.py` |
| гейты | те же C-файлы и проверки, что у pymat | `tests/pygen/run_wasm.sh` |

```
./py-tcc -c -w lib/wasm/wasm_libc.c -o wasm_libc.o
python3 tools/pycabi.py -o libpy.a
./py-tcc -w -nostdlib -nostdinc -Ilib/py/libpy/include -Iinclude prog.c wasm_libc.o libpy.a -o prog.elf
python3 tools/wasmmat.py prog.elf -o prog.wasm
../tools/node tools/wasmhost.js prog.wasm  # запускает точку входа (entry), код выхода = main() & 0xff
```

Второй судья (wasmtime): `python3 tools/wasmmat.py prog.elf -o prog.py` пишет `prog.wasm` и
обёртку `prog.py`; `PYTHONPATH=../tools/py python3 prog.py` запускает то же самое через
`tools/wasmpy.py`.

`wasmmat.py prog.elf -o prog.wasm` пишет только бинарник. Обёртка `prog.py` кладёт рядом
`prog.wasm`, создаёт `wasmpy.WasmModule` и отдаёт его функции через модульный `__getattr__`
(PEP 562), так что `getattr(m, "f")(a, b)` вызвает wasm-функцию `f`. `m.start()` запускает
точку входа. Функции экспортируются под теми же именами, что даёт `pymat` (`f.pyname`).

## 1. Вход

Тот же ELF `EM_PYGEN` (`read_elf`/`parse_ir` из `pymat`):

- IR — текст в секции с `SHF_EXECINSTR` и `type == 1` (`.text`);
- образ данных — секции с `SHF_ALLOC` и `addr != 0`, не `SHF_EXECINSTR`, не
  `.interp/.dyn/.hash/.gnu/.rela` (тот же фильтр, что в `pymat.materialize`): PROGBITS
  копируются, NOBITS — нули;
- `.pycabi` — имена функций C ABI LibPy по адресам; из них `tools/pycabi.py` делает `libpy.a` со слабыми заглушками, а сильные тела даёт `lib/wasm/wasm_libc.c`;
- `entry` — адрес точки входа.

Второго компилятора C нет: ни clang, ни wasm-ld не используются.

## 2. Решения

### 2.1. Цель и адреса: wasm32, адреса 32-битные

Модуль — wasm32, MVP + sign-extension + bulk memory (инструкции `memory.copy`, `i64.extend8_s`
и т.п.). Линейная память 32-битная, поэтому **адреса C — 32-битные wasm-адреса**; значения
указателей в IR при этом остаются 64-битными (`i64`), а при доступе к памяти к адресу
применяется `i32.wrap_i64`.

Причина: все адреса ELF и стекового кадра в образе pygen помещаются в 32 бита (данные
программ начинаются примерно с `0x10000`, а наибольшая из сборок в `build/` — ffmpeg — имеет
несколько мегабайт), а 64-битные значения i64 позволяют сохранить семантику C для `long`,
`long long`, знаковой/беззнаковой арифметики и сравнений указателей без изменений. Это
осознанный выбор, а не ограничение стандарта: `memory64` есть в стандарте, и node 22 и здешний
wasmtime его исполняют. Выбор wasm32 остаётся в силе, потому что 32-битной памяти хватает
всем программам, а i64-адреса в IR не меняются. Если понадобится >4 GiB, нужен wasm64
(`memory64`), и пересмотреть придётся только запись типов адресов, не IR и не кодогенерацию.

**Указатель с ненулевыми верхними 32 битами.** В wasm обращение к памяти делает
`i32.wrap_i64`, то есть старшие 32 бита адреса молча отбрасываются: адрес
`0x1_0000_1234` читает память по `0x1234`. pymat/LibPy на таком адресе дал бы SIGSEGV
(исключение `libpy.process.MemoryFault`). Это известное расхождение; для корректных программ
C адрес всегда помещается в 32 бита.

### 2.2. Модель памяти

- Образ данных ELF отображается 1:1 по виртуальным адресам (данные `.data.ro`, `.data`,
  `.got`, `.dynamic`, `.bss` и т.п. лежат по тем же адресам, что и в ELF);
- стек кадров — выше данных: `stack_limit = data_end`, округлённый вверх до 64 KiB,
  `stack_top = stack_limit + STACK_SIZE`; по умолчанию `STACK_SIZE = 1 << 20` (1 МиБ),
  задаётся `--stack`. Глобальные переменные wasm: `0: __sp` (mutable i64, изначально
  `stack_top`) и `1: __sl` (immutable i64, `stack_limit`);
- страниц памяти — `ceil(stack_top / 64 KiB)`;
- **переполнение стека** — проверка в прологе; при нехватке места над
  `stack_limit + STACK_RESERVE` (64 KiB резерва под служебные вызовы) кадр
  целиком откладывается в кучу через `malloc`, а обычный кадр уходит в стек.
  Спуск ниже `stack_limit + STACK_RESERVE` невозможен; если и куча не дала памяти, это
  `__wasmgen_die`/trap. В pymat стек 16 KiB с дозаказом куска из кучи (`_more`).
- **линейная память растёт**: `memory.grow` используется хозяином (`tools/wasmhost.js`)
  для временных буферов (пути, `getenv`, `getcwd`, строки ошибок); начальный размер
  задаётся метаданными (`memory_pages`). Это не переаллокация: память только растёт, а
  указатели остаются смещениями от нуля. `wasm_libc.c` держит кучу `malloc` в статическом
  массиве 64 МиБ внутри линейной памяти (поэтому начальный размер модуля с `wasm_libc.o`
  около 67-70 МиБ).

### 2.3. ABI функций wasm: int → i64, float → f64

Каждый параметр IR-типа `i8..u64` и каждый указатель передаётся как wasm `i64`; любой
float (`f32`/`f64`) — как `f64`. Результат: `i64` для целых, `f64` для float, ничего для
`void`. Причина: у IR-регистров нет статических типов (один регистр может быть и целым, и
float), а wasm типизирован; единый «широкий» ABI позволяет одному и тому же экспорту быть
вызванным с любым C-типом и не требует выводить C-типы из IR. Точная ширина восстанавливается
нормализацией в точках, где её делает `pymat` (`as_type`), а для внешних вызовов — в обёртке
`wasmpy` по типу из метаданных.

- Целое значение хранится в wasm-локале-регистре в `i64`; нормализация к ширине типа
  (`i8/u8/i16/u16/i32/u32`) делается перед использованием в операции (`i64.extend8_s`,
  `i64.extend16_s`, `i64.extend32_s`, `i64.and 0xff/0xffff/0xffffffff`) — точно в тех точках,
  где `pymat` зовёт `as_type`. Wrap-операции (`add/sub/mul/and/or/xor/shl`) результат не
  нормализуют (как в `pymat`: `norm=None`), счётчик сдвига маскируется `& (w-1)`, знаковые
  деления/сравнения используют знаки по ширине.
- `f32` в регистре всегда хранится как f64, уже округлённый до binary32: `ld.f32` даёт
  `f64.promote_f32`, `st.f32` — `f32.demote_f64`, `add/sub/mul/div.f32` считаются в f32
  (`f32.demote_f64` операндов → f32-операция → `f64.promote_f32`) — для `+ - * /` это
  совпадает с pymat (одиночное округление, 53 ≥ 2*24+2).
- **Один i64-локал на IR-регистр** для всех видов значений: float кладётся туда как биты
  (`i64.reinterpret_f64` / `f64.reinterpret_i64`). Причина: регистры `pymat` нетипизированы, и
  IR законно делает `mov.u64 r4, r1`, где `r1` — float (так в `flt.c`, `call_d`). Раздельные
  int/float локалы теряли значение; общий локал решает это без анализа типов.
- Аргументы вызова — отдельные i64-локалы (`arg...` пишет туда значение, на `call` они
  читаются по индексу). `arg.b<N>` кладёт адрес строки как есть.

### 2.4. Кадры

Пролог функции:
```
fb  = __sp
sp0 = fb - total                  # total = align16(...)
if sp0 < __sl + STACK_RESERVE: кадр взять из malloc(total), fb = p + total
else: __sp = sp0
обнулить кадр [sp0, fb)
сохранить параметры в fb + slot  (по ширине их IR-типа: f32 — 4 байта, f64/i64/указатель — 8)
```

`STACK_RESERVE` = 64 KiB: столько места остаётся над началом данных для служебных вызовов
`malloc`/`free` и т.п. Кадр, которому не хватает места выше резерва, целиком уходит в кучу
(`malloc(total)`), а `__sp` возвращается к значению вызывающего. В эпилоге такой кадр
освобождается `free`.
`total = align16(max(frame, max(-slot) по параметрам, локальные слоты, область va-блоков))`.
`addr rD, L<off>` и `[L<off>]` дают `fb + off`. Эпилог (перед `ret` и при выходе по
умолчанию) восстанавливает `__sp = fb`. Причина: это повторяет модель кадров `pymat`
(`_fb`, `_sp`), но в линейной памяти, и позволяет брать адрес локальной переменной, как в C.

### 2.5. Управление: машина состояний

Плоский IR с `jmp/bnz/bz` разбивается на базовые блоки: лидеры — начало функции, цели переходов,
инструкции после `jmp/bnz/bz/ret/.noreturn`. Для каждой функции:
- если блок один и последняя инструкция не переход — код генерируется плоско;
- иначе:
  ```
  block $exit
    loop $dispatch
      block $b0 ... block $b(K-1)
        local.get $pc
        br_table K-1, K-2, ..., 0 default 0
      end; <код блока K-1>
      end; <код блока K-2>
      ...
      end; <код блока 0>
    end  # loop
  end    # exit
  ```
  Код блока `i` лежит после `end` его блока (ветка на метку блока попадает в начало его кода).
  В конце блока: `jmp` → `pc = target; br $dispatch`; `bz/bnz` → `if (cond) ... else ...`
  с переходом в диспетчер; `ret` → восстановить `__sp` и `return`; `.noreturn` → `unreachable`;
  проваливание в следующий блок — `pc = i+1; br $dispatch`. Для функций с результатом после
  `end`/`end` стоит `unreachable` (диспетчер никогда не выходит проваливанием, это нужно только
  валидатору).
- Цель перехода — как в `pymat.FuncGen.jump_target`: `ins.addr + ins.text.index("@") + 1 + rel`,
  где `rel` — знаковое 32-битное hex-смещение.
- Маркеры `.switch/.swdisp/.endswitch/.goto` игнорируются: IR уже разложен в `bnz/bz/jmp`.
  `goto` и `switch` таким образом работают автоматически; для них не нужно ничего
  дополнительного (в отличие от `pymat`, где функция с `goto` идёт «тяжёлым» путём).

Причина выбора: постоянная глубина стека wasm-блоков и валидный `br_table`; страховка от
переполнения стека wasm при описании блока на каждую точку перехода не нужна.

### 2.6. Вызовы

- Прямой вызов по `$<addr>`: адрес ищется среди функций программы (`fi_by_addr`), код —
  `call <индекс wasm-функции>`. Если адрес не принадлежит программе (в том числе адрес
  функции из `.pycabi`), он становится wasm-импортом с именем функции C ABI; хозяин
  (`tools/wasmhost.js`) даёт для него реализацию. Импорт без реализации в хозяине даёт
  ошибку `wasm host: import <name> is not supported in node`. Ошибка, если адрес не
  известен вообще.
- Косвенный вызов (`call.T rD, rT`): функция-помощник `__fidx(i64) -> i32` сравнивает адрес
  с адресами всех функций программы и возвращает индекс wasm-функции (при несовпадении —
  `unreachable`); затем `call_indirect` через таблицу `funcref` (все функции программы, по
  порядку). Значение C-указателя на функцию — это её ELF-адрес (как в `pymat`, где `FN`
  индексируется адресом). Тип call-site берётся из типов `arg.*` и `call.*` этого места
  вызова; несовпадение объявленной сигнатуры функции с call-site — ошибка валидации wasm
  (тип `call_indirect` проверяется в таблице).
- `ret.f32` в функции: округлить до f32 и вернуть f64 (обёртка вернёт float).

### 2.7. `varargs`

`va_list` в pygen — указатель на упакованные 8-байтовые слоты (`_va_pack` в `pymat`).
Повторено так:
- в месте вызова функции с `vararg` материализатор заранее (`scan_args`, `scan_varargs`)
  находит `arg` с индексами ≥ числа фиксированных параметров; в кадре **вызывающего**
  резервируется va-блок (слоты по 8 байт; `arg.b<N>` занимает `(N+7)&-8` байт) сразу под
  IR-кадром, чтобы не пересечь локальные слоты;
- перед `call` аргументы-переменные упаковываются в этот блок: целые `i64.store`, float
  `f64.store` (f32 предварительно округляется), `arg.b<N>` — `memory.copy` на `N` байт;
- указатель на блок передаётся последним скрытым параметром wasm-функции (i64);
- `vastart rD` записывает в регистр этот скрытый параметр; дальнейшие `va_arg` в IR — это
  ручная арифметика указателя и `ld`, как и в `pymat` (например, `vsum`/`count` из
  `tests/pygen/call.c`).

Причина: тот же расклад, что `pymat._va_pack`, и не нужно ломать IR; блок живёт в кадре
вызывающего, потому что `va_list` не должен переживать вызов.

### 2.8. Библиотека C, процессы, setjmp, VLA

**Библиотека C внутри wasm.** `lib/wasm/wasm_libc.c` компилируется тем же `py-tcc` в
объектный файл и линкуется в программу перед `libpy.a`:

```
./py-tcc -c -w lib/wasm/wasm_libc.c -o wasm_libc.o
python3 tools/pycabi.py -o libpy.a
./py-tcc -w -nostdlib -nostdinc -Ilib/py/libpy/include -Iinclude prog.c wasm_libc.o libpy.a -o prog.elf
```

`pycabi.py` по-прежнему пишет `libpy.a` — заглушку со слабыми символами всех имён `.pycabi`
(у неё нет тел, только адреса-имена). Сильные определения из `wasm_libc.c` их перекрывают;
всё, чего в `wasm_libc.c` нет, остаётся wasm-импортом и обрабатывается хозяином
(`tools/wasmhost.js`). В `wasm_libc.c` сейчас:

- память и строки: `memcpy/memmove/memset/memcmp/memchr`, `strlen/strcpy/strncpy/strcat/strncat/
  strcmp/strncmp/strchr/strrchr/strstr/strspn/strcspn/strpbrk/strtok/strtok_r/strdup/strndup`;
- `ctype`, `abs/labs/llabs`;
- `malloc/calloc/realloc/free/aligned_alloc/memalign/posix_memalign` — в статическом массиве
  64 МиБ внутри линейной памяти;
- `strtoul/strtol/strtoull/strtoll`, `atoi/atol/atoll`, `qsort`, `bsearch`;
- `printf/vprintf/fprintf/vfprintf/sprintf/vsprintf/snprintf/vsnprintf/dprintf/puts/putchar/
  putc/fputc/fputs/getchar/getc/fgetc/fgets/ungetc/fopen/fdopen/fclose/fflush/fread/fwrite/
  fseek/ftell/rewind/feof/ferror/clearerr/setvbuf/setbuf/setlinebuf` — буферизация 4 KiB,
  таблица `wfiles[64]` плюс `stdin/stdout/stderr`; `__wasmgen_atexit()` сбрасывает буферы;
  `exit(status)` зовёт его и `_exit(status)`;
- `getopt/getopt_long/getopt_long_only` с глобалами `optarg`, `optind`, `opterr`, `optopt`
  (поведение и сообщения как у glibc).

**setjmp/longjmp.** Реализованы без развёртки стека wasm, через активации:
- `setjmp(env)` (прямой вызов) пишет в `jmp_buf` тройку `(активация, id места, fb)` и даёт 0;
  активацию выдаёт хозяин (`__sj_enter() -> номер`), а на выходе из функции с замершим
  setjmp вызывается `__sj_leave(номер)`; это не даёт сделать longjmp в уже вернувшуюся функцию;
- `longjmp(env, val)` — вызов хоста, который записывает адрес `env` и `val` в модульные
  глобалы `G_LJ`/`G_LJV`. После каждого вызова в сгенерированном коде стоит проверка: если
  `G_LJ` указывает на setjmp этой функции, регистр результата получает `val` (0 заменяется
  на 1), `G_LJ` гасится и исполнение продолжается с нужного блока; если setjmp в этой
  функции нет, функция возвращает значение по умолчанию и раскручивается к вызывающему.
  Сообщения UB (ISO C 7.13.1.1/7.13.2.1) печатает хозяин, код выхода 134, как у pymat.

**VLA и alloca.** Поддержаны. `vla`/`vlasize`/`ld sp`/`st sp` обрабатываются в
`FuncGen`; массив меньше `FRAME_LIMIT` и помещающийся выше `stack_limit` живёт в стеке
(`__sp` сдвигается), иначе берётся блок из `malloc` с записью в список; список
освобождается на выходе из области/функции. При setjmp id списка сохраняется в `jmp_buf`,
и longjmp освобождает только записи, созданные после setjmp (ISO C 6.8.4.2p2). Неверные
переходы через границу VLA дают ошибки компиляции, как в `pymat.check_vla_jumps`.

**Процессы и хозяин.** В wasm нет системных вызовов: всё, что делает ОС (файлы, время,
процесс, атомики, setjmp-активации), пересекает границу wasm-импортом. Полный список — в
2.11. `system()` есть в хозяине node через `child_process`; `fork`/`exec`/`waitpid` и
истинные сигналы в `tools/wasmhost.js` пока не реализованы (см. 2.11 и 4).

**always_inline, -finline-functions, -fno-whole-program.** Модуль всегда содержит все
функции и экспортирует их; инлайна нет (это оптимизация, на семантику не влияет).

### 2.9. Где это исполняется

Главный хозяин теперь **node 22** (`tools/node`) со скриптом `tools/wasmhost.js`, потому что
цель — браузерный воркер под Tampermonkey, а node ближе всего к браузеру (тот же V8, без
`SharedArrayBuffer`/потоков по умолчанию). Программу запускают так:

```
python3 tools/wasmmat.py prog.elf -o prog.wasm
../tools/node tools/wasmhost.js prog.wasm [аргументы]
```

Второй судья и отладочный хозяин — **wasmtime для Python** (`PYTHONPATH=tools/py`) через
`tools/wasmpy.py`: `python3 tools/wasmmat.py prog.elf -o prog.py` пишет `prog.wasm` и
обёртку `prog.py`; `PYTHONPATH=../tools/py python3 prog.py` запускает то же самое. `wasmpy`
сам ищет `wasmtime` в `tools/py` относительно себя (или в `WASMTIME_PY`). Эталон поведения C
— gcc, а для семантики материализатора — `pymat`/LibPy. wabt (`tools/wabt`) использован для
проверки и дизассемблирования.

### 2.10. Метаданные и экспорт

- Экспортируются все IR-функции под их `pyname` (правило имён — как в `pymat.analyze`):
  если имя не идентификатор, начинается с `_`, совпадает с ключевым словом или встроенным
  именем Python, conflict или `v<число>`/`p<число>`, становится `<имя>__<addr hex>`;
- `_start: () -> i32` — вызывает точку входа (с нулями вместо параметров) и возвращает
  `результат & 0xff` (как `sys.exit(entry & 0xff)` в `pymat`);
- `memory`;
- кастомная секция `wasmgen` — JSON с `generator`, `format`, `entry`, `memory_pages`,
  `stack_top`, `stack_limit`, `data_end`, `imports`, `pyvars`, `functions:
  {pyname: {addr, params, result, vararg, wasm_params, wasm_result}}`, `cabi`, `atexit`.
  Её читают `wasmhost.js` и `wasmpy` (для конвертации аргументов/результатов); `wasmhost.js`
  после возврата `_start` вызывает функцию `atexit` из метаданных (если она есть), чтобы
  сбросить буферы `stdio` модуля.

### 2.11. Граница с хозяином (JavaScript)

Граница узкая: то, что ОС делает по сути, пересекает её импортом, а `memcpy`/`strlen`/
`printf`/`malloc` и остальная библиотека C работают внутри wasm (`wasm_libc.c`). Данные
передаются через линейную память: указатель — это адрес в линейной памяти (i64, младшие 32
бита), строка — C-строка UTF-8 с нулём на конце. Целые аргументы и результаты ходят как
wasm `i64`, числа с плавающей точкой — как `f64`/`f32`; `void` не возвращает значения.
Ошибки POSIX возвращаются как `-1`, а код ошибки хозяин пишет в ячейку, адрес которой даёт
`__errno_location()`. Это и есть список, по которому будет писаться `vos.js`.

**Файлы и файловая система.**
- `open(path, flags:int, mode:int) -> fd` — открыть файл; ошибка `-1`.
- `close(fd) -> 0|-1`.
- `read(fd, buf:ptr, n:int) -> n:int|-1`, `write(fd, buf:ptr, n:int) -> n:int|-1`.
- `pread(fd, buf:ptr, n:int, off:int) -> n:int|-1`, `pwrite(fd, buf:ptr, n:int, off:int) -> n:int|-1`.
- `lseek(fd, off:int, whence:int) -> off:int|-1` (`whence`: 0 — начало, 1 — текущая, 2 — конец).
- `fstat(fd, buf:ptr) -> 0|-1`, `stat(path, buf:ptr) -> 0|-1`, `lstat(path, buf:ptr) -> 0|-1`
  — пишут `struct stat` в формате LibPy.
- `access(path, mode:int) -> 0|-1`, `unlink(path) -> 0|-1`, `remove(path) -> 0|-1`,
  `rename(old, new) -> 0|-1`, `mkdir(path, mode:int) -> 0|-1`, `rmdir(path) -> 0|-1`,
  `chmod(path, mode:int) -> 0|-1`, `fsync(fd) -> 0|-1`.
- `getcwd(buf:ptr, size:int) -> ptr|0`, `chdir(path) -> 0|-1`.
- `realpath(path, resolved:ptr) -> ptr|0`, `readlink(path, buf:ptr, size:int) -> n:int|-1`.
- `getenv(name) -> ptr|0` — указатель на строку в арене хозяина (освобождать не нужно).

**Процесс, окружение, время.**
- `getpid() -> int`, `getppid() -> int`, `getuid() -> int`, `geteuid() -> int`,
  `getgid() -> int`.
- `getpwuid(uid:int) -> ptr` — `struct passwd` в арене хозяина (`pw_name`, `pw_uid`, `pw_gid`).
- `getrusage(who:int, buf:ptr) -> 0|-1` — сейчас обнуляет 144 байта.
- `sysconf(name:int) -> int` — для 8 (`_SC_PAGESIZE`) даёт 4096, иначе `-1`.
- `system(cmd) -> status:int` — в node запускает `child_process.spawnSync(cmd, {shell:true})`
  и ждёт завершения; в браузере такой синхронный запуск невозможен.
- `exit(code:int)`, `_exit(code:int)` — завершают программу с кодом `code & 0xff`;
  `abort() ->` код 134.
- `atexit(fn:ptr) -> 0` — хозяин записывает адрес функции; сейчас `wasmhost.js` его не
  вызывает (буферы `stdio` сбрасывает `__wasmgen_atexit`, который хозяин зовёт по метаданным
  после возврата точки входа).
- `time(tp:ptr) -> сек:int` (пишет i64 по `tp`, если он не 0).
- `gettimeofday(tv:ptr) -> 0` — пишет `{sec:int64, usec:int64}`.
- `clock_gettime(clk:int, tp:ptr) -> 0` — пишет `{sec:int64, nsec:int64}`.
- `localtime(tp:ptr) -> ptr`, `gmtime(tp:ptr) -> ptr` — `struct tm` в арене хозяина.
- `nanosleep(req, rem) -> 0`, `sleep(sec) -> 0`, `usleep(usec) -> 0`, `sched_yield() -> 0` —
  сейчас заглушки, потому что хозяин синхронный и не может ждать, не блокируя воркер.

**stdio, ошибки, числа.**
- `__errno_location() -> ptr` — адрес 8-байтовой ячейки `errno`.
- `isatty(fd:int) -> 0|1`.
- `setvbuf(stream, buf, mode, size) -> 0`, `setbuf(stream, buf) -> 0`,
  `setlinebuf(stream) -> 0` — заглушки: буферизация целиком в `wasm_libc.c`.
- `strerror(code:int) -> ptr` — строка ошибки в арене хозяина.
- `strtod(s, endp:ptr) -> f64`, `strtold(s, endp) -> f64`, `strtof(s, endp) -> f64`,
  `atof(s) -> f64`.

**Сигналы (пока заглушки).**
- `signal(sig, handler) -> ptr`, `sigaction(sig, act, oldact) -> int`,
  `sigemptyset(set)`, `sigfillset(set)`, `sigaddset(set, sig)`, `sigdelset(set, sig)`,
  `sigismember(set, sig)`, `sigprocmask(how, set, oldset)`, `kill(pid, sig)` — сейчас
  возвращают 0 и ничего не делают.

**setjmp/longjmp.**
- `sj_enter()` / `__sj_enter() -> активация:int` — выдать номер живой активации.
- `sj_leave(активация)` / `__sj_leave(активация)` — закрыть активацию при возврате функции.
- `longjmp(env, val)` / `_longjmp(env, val)` / `siglongjmp(env, val) -> void` — хозяин читает
  номер активации из `env`, проверяет, что она жива, кладёт `env` и `val` (0 заменяется на 1)
  в экспорты `__lj_env`/`__lj_val`; сгенерированный код после каждого вызова сам выполняет
  переход. Неверный `env` или возвращённая функция печатают сообщение UB (ISO C 7.13.2.1) и
  дают код 134.

**Атомики и синхронизация.**
- Для каждой ширины `1/2/4/8`: `__atomic_load_<w>(p)`, `__atomic_store_<w>(p, v)`,
  `__atomic_compare_exchange_<w>(p, expected, v)`, `__atomic_exchange_<w>(p, v)`,
  `__atomic_fetch_add/sub/or/xor/and/nand_<w>(p, v)`,
  `__atomic_add/sub/or/xor/and/nand_fetch_<w>(p, v)`.
- `atomic_flag_test_and_set[_explicit](p)`, `atomic_flag_clear[_explicit](p)`,
  `__atomic_is_lock_free(size)`.
- `atomic_signal_fence`, `atomic_thread_fence` — заглушки, возвращают 0.

**Математика.**
- `sin, cos, tan, asin, acos, atan, sinh, cosh, tanh, exp, exp2, expm1, log, log2, log10,
  log1p, sqrt, cbrt, fabs, ceil, floor, trunc, round, nearbyint, rint, sign` и их `f`-варианты
  (`sinf`, ...) — один `f64`-аргумент, `f64`-результат.
- `pow, atan2, fmod, hypot, copysign, fmax, fmin` и их `f`-варианты — два аргумента.
- `ldexp(x, e)`, `ldexpl(x, e)`, `ldexpf(x, e)`.

**Диагностика и ошибки материализатора.**
- `__libpy_assert_fail(file, line, expr)` — печатает `<file>:<line>: assertion '<expr>'
  failed` и завершает программу с кодом 134.
- `__wasmgen_die(kind, x, y, where_id)` — печатает диагностику и завершает с кодом 1:
  `1` — VLA из `x` элементов (UB, C11 6.7.6.2p5); `2` — размер VLA `x * y` не помещается;
  `3` — нет памяти на VLA размера `x`; `4` — longjmp в область VLA, которую покинули;
  `5` — нет `x` байт стека; `6` — нет памяти на кадр `x` байт.
- `__fidx_unknown(addr)` — вызов функции по адресу, которой нет среди функций программы:
  для `setjmp`/`_setjmp`/`sigsetjmp`/`__sigsetjmp` печатает сообщение UB (ISO C 7.13.1.1) и
  код 134, для остальных — `pygen: call to <name> through a pointer is not supported in wasm`
  и ошибка.

**Что граница ещё не покрывает.** В `tools/wasmhost.js` из имён, нужных собранным
программам, пока нет: `__libpy_raise, clock, closedir, creat, ctime, dup, dup2, execve,
execvp, fchmod, fchown, fcntl, fork, frexp, ftruncate, gmtime_r, ioctl, localtime_r, mkstemp,
mktime, mmap, opendir, pclose, perror, pipe, popen, readdir, scalbn, sscanf, strcasecmp,
strftime, strncasecmp, symlink, utimes, wait, waitpid`. `mmap` нужен `posix.c`, `scanf` и
`sscanf` нужны тестам и sqlite/busybox/ffmpeg, `opendir/readdir` и остальное — busybox/
sqlite/ffmpeg.

**Как эта граница ляжет на несколько процессов, fork/waitpid, блокирующее чтение и сигналы.**
Сейчас каждый запуск — один синхронный стек wasm в одном воркере; `SharedArrayBuffer` на
чужой странице обычно недоступен, значит нет ни потоков wasm, ни `Atomics.wait`. Синхронный
вызов хозяина не может ни уснуть до прихода сообщения из другого процесса, ни дать поработать
другому процессу: пока C-код стоит в импорте `read`, стек wasm занят и его некому сохранить.
Поэтому выбрано так:
1. **Один процесс на один стек.** Файловые вызовы в node выполняются синхронно
   (`fs.*Sync`) и сразу возвращаются. В браузере настоящие файловые операции (OPFS,
   File System Access) асинхронные, поэтому для них потребуется асинхронный хозяин (ниже).
2. **`fork`/`waitpid`** в будущей vos.js — это создание нового экземпляра того же
   wasm-модуля и запись его в таблицу процессов хозяина. Родитель после `fork` получает pid,
   ребёнок — 0. Если родитель зовёт `waitpid` синхронно, хозяин запускает дочерний экземпляр
   до остановки/завершения прямо внутри этого вызова (глубокий, но обычный JS-вызов) и
   возвращает статус. Для конвейера с параллельно живущими процессами этого мало: один из
   процессов должен уметь остановиться в середине C-стека.
3. **Блокирующее чтение из канала и `waitpid`** без `SharedArrayBuffer`/`Atomics.wait`
   делаются приостановкой стека wasm. Рекомендуемый путь для vos.js: если доступен
   `WebAssembly.Suspending`/`WebAssembly.promising` (JSPI), объявить все ОС-импорты
   suspending, а экспортированные функции запускать через `WebAssembly.promising`; тогда
   `read`/`waitpid` возвращают Promise, а планировщик хозяина переключает процессы по await.
   Если JSPI недоступен, нужен Asyncify-подобный трансформ wasm — сохранять стек и локальные
   переменные в линейную память на входе в каждый ОС-импорт и восстанавливать при
   возобновлении; это можно делать в `wasmmat.py` на уровне генерируемых функций. Пока
   ничего из этого не реализовано: в node один процесс, а `sleep`/`nanosleep` — заглушки.
4. **Сигналы** при синхронном планировщике доставляются только в точках вызова хозяина:
   хозяин держит у каждого процесса маску ожидающих сигналов и проверяет её в начале
   каждого импорта (и, при необходимости, в дополнительных точках между вызовами
   сгенерированного кода); обработчик вызывается, только когда стек этого процесса наверху.
   Асинхронного прерывания посреди чистой арифметики без таймера/потоков быть не может. В
   `wasmhost.js` сигналы пока заглушки.

## 3. Расхождения с PYGEN.md / pymat (и причины)

1. **Выравнивание**. В wasm `memarg` align — подсказка, невыровненные `load/store` всегда
   легальны. Поэтому теги `a<N>`/`u<N>` и развилки `pyalign` (`fast if _ok else slow`) не
   генерируются; нет `-fsanitize=alignment`, опровержения приведений и `-Walign`. Гейт `align`
   проверяет только значения (3872/3872), а не наличие `_ok` в сгенерированном коде. Причина:
   семантика wasm не может упасть на невыровненном доступе.
2. **Деление на ноль**. `pymat` возбуждает `ZeroDivisionError` Python; wasm — `unreachable`
   (trap wasmtime). C-семантика — UB, так что поведение не определено ни там, ни там.
   `INT_MIN / -1` для 64-битных знаковых специально охраняется (как у `pymat`: результат
   `2^(w-1)`); для узких ширин охраны не нужно, т.к. деление идёт после нормализации в i64.
3. **f32**. В pymat f32-операция считается в double и округляется при первом использовании
   (`norm="f32r"`); в wasm мы округляем результат каждой f32-операции (f32 demote → op →
   promote). Для `+ - * /` это одно и то же округление; НО f32-сравнение в pymat при
   `-ffast-float` может сравнивать неокруглённые double-значения, в wasm всегда сравниваются
   уже округлённые f32-значения. По умолчанию (`fast_float=False`) pymat тоже округляет.
4. **Стек и VLA**. Стек фиксированный (по умолчанию 1 МиБ, настраивается `--stack`); над
   `stack_limit` оставлен резерв `STACK_RESERVE` = 64 KiB, кадры, которым не хватает места
   выше резерва, целиком откладываются в кучу через `malloc`, при нехватке памяти —
   `__wasmgen_die`/trap. У pymat — 16 KiB и дозаказ из кучи (`_more`). VLA поддержаны:
   маленькие и помещающиеся VLA живут в стеке, остальные — в `malloc` с учётом времени жизни
   и освобождением при выходе из области; проверка неверных переходов на месте.
5. **Ширина целых при ветвлении**. `bz/bnz` проверяют сырое 64-битное значение регистра
   (`i64.eqz`), как `pymat` проверяет истинность сырого Python int. При переполнении 64 бит
   Python int у pymat неограничен, в wasm значение заворачивается по модулю 2^64. На практике
   все значения IR — производные 32/64-битных типов и совпадают; расхождение возможно только
   после накопления переполнений без нормализации.
6. **Функция с разными типами `ret`** в одном теле (например `ret.i32` и `ret.f64`) не
   поддерживается (ошибка `functions returning several types`): у wasm-функции один тип
   результата. `pymat` такое допускает.
7. **Библиотека C**. Реализована внутри wasm (`lib/wasm/wasm_libc.c`): память, строки,
   `malloc`, `printf`, `stdio`, `getopt`, `strto*`, `qsort`; `setjmp`/`longjmp` сделаны через
   активации хозяина, VLA поддержаны (см. 2.8). Чего нет в `wasm_libc.c` (например,
   `scanf`/`sscanf`, регулярные выражения), остаётся wasm-импортом; `fork`/`exec`/`waitpid`
   и сигналы не реализованы хозяином.
8. **FFI-адреса функций**: C-указатель на функцию — это ELF-адрес (i64), не индекс таблицы;
   вызов идёт через `__fidx` + `call_indirect`. Из этого несовпадение типов call-site и
   объявленной сигнатуры ловится валидатором wasm как ошибка (у pymat — Python TypeError).
9. **`_more`/куча**: в wasm нет кучи pygen; `malloc` из `wasm_libc.c` работает в статическом
   массиве 64 МиБ внутри линейной памяти wasm.
10. **`-fno-whole-program`**: модуль всегда экспортирует все функции.
11. **Указатель с ненулевыми верхними 32 битами**: `i32.wrap_i64` при обращении к памяти
    молча отбрасывает старшие 32 бита (см. 2.1); `pymat`/LibPy на таком адресе дали бы
    SIGSEGV.

## 4. Проверки

```
sh tests/pygen/run_wasm.sh
```

Это те же C-файлы, генераторы (`gen_alu2.py`, `gen_grid_ref.py`, `gen_ctl_fuzz.py`,
`gen_flt.py`) и проверки (`grid_check.py`, `alu2_check.py`, `flt_check.py`), что в
`tests/pygen/run.sh`. Стадии 1–6 (чистый счёт) по-прежнему исполняются в wasmtime через
`tools/wasmpy.py` как второй судья; программы с библиотекой C, VLA-гейты, fuzz whole
program, goto, setjmp, fuzz и UB, selfhost и tests2 — в node через `tools/wasmhost.js` и
`wasm_libc.o`.

Последний прогон (wasm-гейты на node 22, около 61 с):
`wasm gates passed: 39`, скрипт выходит с кодом 1, потому что в конце есть список не
прошедших гейтов. Прошли:
- 9 чистых гейтов: `return42`, `arith1`, `alu2`, `ctl`, `fuzz`, `mem`, `call`, `align`,
  `flt`;
- `fuzz, whole program`, `goto 0..3`, `setjmp (exit 3)`,
  `setjmp_ub: 3 compile errors, 3 traps`;
- программы с библиотекой C: `names`, `errno`, `dead`, `cond`, `exits`, `opt`, `inline`,
  `files`, `files, stdout to a full disk`, `volatile (exit 80)`, `ainline`, `getopt`,
  `getopt_own`, `frame_ends`, `frame_outside`, `noreturn (exit 7)`, `paren_str`, `ladder`,
  `link: objects, library, partial link`;
- VLA: `vla: vla.c, stack.c, 7 UB cases, 17 jumps as gcc`, `vla fuzz`;
- selfhost: `selfhost wasm: hello.o, tcc.o (721970 bytes), foldub.o as the native tcc`;
- `tests2`: gate 117/121 PASS (4 известных FAIL в `tests2.wasm.fail`); ещё 2 теста вне
  `tests2.pass` дают `ERR compile` (`90_struct-init`, `119_random_stuff`).

Не проходят в node (5 гейтов из `run.sh`):

| гейт | причина |
|---|---|
| `posix` | `wasm host: import mmap is not supported in node`; в `tools/wasmhost.js` нет `mmap/munmap` и части POSIX-вызовов |
| `signals` | `signal/sigaction/sigprocmask/kill` — заглушки в `tools/wasmhost.js`, настоящих сигналов нет |
| `scanf`, `scanf: a missing pointer` | в `wasm_libc.c` нет `scanf/sscanf/vscanf/vsscanf` |
| `regex` | в `wasm_libc.c` нет `regcomp/regexec/regerror/regfree` |

`tests2` в node: 117/121, из них 4 известных непроходящих:
`42_function_pointer` (вывод отличается: `fprintf` через указатель на функцию ничего не
печатает), `124_atomic_counter` и `144_tls` (`pthread_create` не поддержан в node без
потоков/`SharedArrayBuffer`), `151_atomic_header` (вызов `atomic_signal_fence` через
указатель не поддержан в wasm).

Запуск в node без Python (все гейты с библиотекой C идут так):
```
python3 tools/wasmmat.py prog.elf -o prog.wasm
../tools/node tools/wasmhost.js prog.wasm [аргументы]
```
`wasmhost.js` требует только стандартный модуль node; Python нужен лишь для `wasmmat.py`
(как и раньше, сам материализатор остаётся на Python).

### Замеры на настоящих программах (node + wasm_libc.o против pymat)

Обе программы собраны с библиотекой C внутри wasm и запущены в node 22 через
`tools/wasmhost.js`; pymat-версия — из того же дерева, с тем же набором флагов.

| что | wasmmat + node | pymat/LibPy | вывод |
|---|---|---|---|
| `tcc.c` → `tcc.o` (x86-64, `-U__x86_64__`) | 0,70 с и 0,50 с | 6,31 с и 6,71 с | объекты побайтово совпали (`cmp`) — оба 721970 байт |
| sqlite3: 30000 строк, индекс, два запроса (`/tmp/w2/test.sql`) | 1,70 с и 1,70 с | 19,15 с и 18,54 с | stdout совпал: `4286|64292143` и `row-12345-abcdefghij` |

Для сравнения, `build/tcc.py` (сборка под pygen) собирает `tcc.c` за 9,9–10,5 с; поэтому для
честного замера pymat-версия была собрана с той же целью x86-64.

До переноса библиотеки C в wasm было наоборот: пользователь замерял 12,4 с против 7,4 с для
`tcc.c` и 25,6 с против 11,4 с для sqlite, а профиль показывал 555 тысяч вызовов wasm→Python
за самосборку, 95% времени — обвязка (`trampoline`, проверка типов wasmtime, `_decode_arg`).
После переноса в `wasm_libc.c` обвязки почти нет: в тёплом запуске `tcc.wasm` в node
0,5–0,7 с, `sqlite3.wasm` — 1,7 с.

Диспетчер `br_table` на каждую функцию (2.5) не переделывался: после переноса библиотеки C
в wasm настоящие программы уже быстрее pymat в 10–12 раз, и отдельного замера, который
показал бы выигрыш от настоящих блоков/циклов, нет. Если он понадобится, менять следует
только после профилирования.

Python-ветка остаётся зелёной: `sh tests/pygen/run.sh` — 106 строк `PASS`, 0 `FAIL`
(включая `tcc-in-Python tests2: 155/155` и selfhost), `python3 vos/src/test.py build/dist` —
`PASS`.

## 5. Что дальше

1. Поднять оставшиеся гейты `tests/pygen/run.sh`: `scanf/sscanf` в `wasm_libc.c`;
   `mmap`/часть POSIX-вызовов и настоящие сигналы в `wasmhost.js`; регулярные выражения
   `regcomp/regexec/regerror/regfree` (сообщения glibc, образец — `lib/py/libpy/regex.py`).
2. Расширить `tools/wasmhost.js` под busybox/sqlite/ffmpeg: `opendir/readdir/closedir`,
   `popen/pclose`, `strftime/mktime/localtime_r/gmtime_r`, `strcasecmp/strncasecmp`,
   `mkstemp`, `utimes`, `fcntl/ioctl`, `fchmod/fchown`, `ftruncate`, `pipe`,
   `dup/dup2`, `fork/exec*/waitpid` (см. 2.11).
3. Для будущей vos.js: выбрать и проверить способ приостановки wasm-стека для блокирующего
   чтения/`waitpid`/сигналов (JSPI `WebAssembly.Suspending`/`WebAssembly.promising` или
   Asyncify-подобный трансформ wasm), описанный в 2.11.
4. Настоящие программы: `build/tcc.elf` (уже собирает `hello.c` и `tcc.c` побайтово как
   родной tcc; см. selfhost-гейт), `build/sqlite3.elf`, `build/busybox.elf`,
   `build/ffmpeg.elf`. Для busybox/ffmpeg пока не хватает перечисленных POSIX-вызовов
   хозяина; VLA для busybox уже готов (VLA-гейт зелёный).
