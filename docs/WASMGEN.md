# wasmgen: wasm-материализатор для pygen

Материализатор `wasm` — двойник `tools/pymat.py`: тот же вход (ELF с IR от `py-tcc`, то есть
от `py-gen.c`), та же семантика C (`docs/PYGEN.md`), тот же разбор IR (`pymat.read_elf`,
`pymat.parse_ir`), но результат — модуль WebAssembly, а не модуль Python.

| слой | что | где |
|---|---|---|
| компилятор | tcc + `py-gen.c`: C → IR в секции `.text` ELF `EM_PYGEN` | этот репозиторий, `./py-tcc` |
| материализатор | Python (только stdlib): IR → байты wasm | `tools/wasmmat.py` |
| библиотека C | C, компилируется `py-tcc` и линкуется в программу: память, строки, malloc, точный printf/scanf, stdio, getopt, strto* и регулярные выражения | `lib/wasm/wasm_libc.c` |
| ядро хозяина | чистый JavaScript без node-глобалов: память wasm, числа, дескрипторы, сигналы, время, процессы, планировщик | `tools/wasmcore.js`, `tools/wasmproc.js` |
| слой node | тонкая обвязка: файлы и каталоги, консоль, время, вход Ctrl-C, реестр программ, запуск процессов | `tools/wasmhost.js` |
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
  strcmp/strncmp/strchr/strrchr/strstr/strspn/strcspn/strpbrk/strtok/strtok_r/strdup/strndup`,
  `strcasecmp/strncasecmp`;
- `ctype`, `abs/labs/llabs`;
- `malloc/calloc/realloc/free/aligned_alloc/memalign/posix_memalign` — в статическом массиве
  64 МиБ внутри линейной памяти;
- `strtoul/strtol/strtoull/strtoll` (переполнение и `ERANGE` как в glibc, границы
  `LONG_MIN`/`LONG_MAX`/`ULLONG_MAX`), `atoi/atol/atoll`, `qsort`, `bsearch`; `qsort` —
  introsort: Hoare-разбиение с опорным средним элементом, insertion sort на хвостах до 16
  элементов и heapsort при глубине рекурсии больше `2 * floor(log2 n)`, поэтому худший случай
  остаётся `O(n log n)` на убывающих, равных и пилообразных данных;
- `printf/vprintf/fprintf/vfprintf/sprintf/vsprintf/snprintf/vsnprintf/dprintf/puts/putchar/
  putc/fputc/fputs/getchar/getc/fgetc/fgets/ungetc/fopen/fdopen/fclose/fflush/fread/fwrite/
  fseek/ftell/rewind/feof/ferror/clearerr/setvbuf/setbuf/setlinebuf` — буферизация 4 KiB,
  таблица `wfiles[64]` плюс `stdin/stdout/stderr`; `__wasmgen_atexit()` сбрасывает буферы;
  `exit(status)` зовёт его и `_exit(status)`. Числа с точкой (`%f`, `%e`, `%g`, `%a`) считаются
  точно по десятичным цифрам двоичного double и округляются как glibc; `%lld`/`LLONG_MIN`
  печатается с знаком;
- `scanf/sscanf/fscanf/vscanf/vsscanf/vfscanf` — с теми же форматами и сообщением о нехватке
  указателей, что у LibPy;
- `regcomp/regexec/regerror/regfree` — собственный разборчик POSIX-выражений с кодами и
  сообщениями ошибок glibc;
- `perror`, `strerror` (таблица сообщений glibc для errno в самой `wasm_libc.c`, без
  хозяина), `strsignal` (имена сигналов там же), `popen/pclose` — обёртки над хозяином
  `__wasmgen_popen`/`__wasmgen_pclose`;
- `getopt/getopt_long/getopt_long_only` с глобалами `optarg`, `optind`, `opterr`, `optopt`
  (поведение и сообщения как у glibc).

Всё остальное (файлы, время, каталоги, сигналы, `mmap`, атомики и т.п.) реализует хозяин; их
состав — в 2.11.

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

**Процессы и хозяин.** В wasm нет системных вызовов: всё, что делает ОС (файлы, каталоги,
время, процесс, сигналы, `mmap`, атомики, setjmp-активации), пересекает границу wasm-импортом.
Полный список — в 2.11. `system()`, `popen()`, синхронная доставка сигналов, `fork`/`execve`/
`waitpid`/`pipe`/`dup2` и планировщик процессов на копируемом стеке реализованы в
`tools/wasmcore.js` и `tools/wasmproc.js`; `tools/wasmhost.js` даёт ядру файлы, время,
консоль и сигналы node (см. 2.11 и 2.12).

**Терминал.** Дисциплина строки (termios, `ICANON`/`ECHO`/`ISIG`, сырой режим, эхо,
`VEOF`, `VINTR` и т.п.) живёт в `tools/wasmterm.js` — чистом JavaScript без node и без
`require`. Хозяин (node или браузерный воркер) только подаёт байты (`feedTerminal`) и
принимает байты вывода (`H.writeTerminal`), а размер окна сообщает через `H.ttySize` и
`resizeTerminal`. Программа видит обычные `tcgetattr`/`tcsetattr`/`tcflush`/`TIOCGWINSZ`;
подробности и номера `fcntl` — в 2.11.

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

Переменные окружения `wasmhost.js`: `WASMGEN_PROGDIR` — каталог реестра программ
`NAME.wasm` для `exec` по имени (программа `NAME` побеждает busybox-апплет с тем же именем,
`busybox.wasm` — запасной вариант; каталог корневого модуля тоже просматривается);
`WASMGEN_BUSYBOX` — явный путь к busybox; `WASMGEN_WASMMAT` — путь к `tools/wasmmat.py`:
если `exec` открывает ELF-файл внутри текущего каталога процесса, хозяин материализует его в
wasm (`--copy-stack`) и запускает (так работает `tcc -nostdlib m.c -o a.out && ./a.out`;
`WASMGEN_PYTHON` задаёт питон, по умолчанию `python3`); `WASMGEN_INTERACTIVE=1` включает
интерактивный режим без tty (доставка Ctrl-C потомкам); `WASMGEN_VIRTUAL_TIME=1` включает
условные часы (для гейтов). По умолчанию время настоящее: `date +%s` совпадает с
`sleep N`, а `sleep` ждёт через `setTimeout` планировщика, отдавая цикл событий node.
Виртуальные часы начинаются с 1700000000 секунд и перескакивают к ближайшему сроку только
тогда, когда все процессы спят.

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
`__errno_location()`.

Реализация разделена на три чистых модуля ядра и тонкий слой хозяина:
- `tools/wasmcore.js`, `tools/wasmproc.js` и `tools/wasmterm.js` — ядро на чистом
  JavaScript. Оно не требует `require`, `process`, `Buffer`, `fs`, `os`, `child_process`,
  `setTimeout`, `SharedArrayBuffer` и не использует `Atomics.wait`. В ядре таблица
  дескрипторов, процессы, сигналы, время, пути, все C-вызовы ниже и планировщик; `wasmterm.js`
  держит дисциплину терминальной строки. Наружу (в хозяина) ядро выходит только методами
  одного объекта `H`. Гейт `tests/pygen/wasmcore_vm_check.js` запускает ядро в `vm` без
  node-глобалов, удаляя оттуда и `SharedArrayBuffer`/`Atomics`, с файловой системой в
  памяти.
- `tools/wasmhost.js` — тонкий слой node: создаёт `H`, подаёт в ядро байты терминала
  (`core.feedTerminal`/`endTerminal`/`resizeTerminal`, см. ниже) и вызывает
  `WasmGenCore.create(H, options).run()`. Для браузерного воркера (`vos.js`) пишется такой
  же слой; ядро менять не нужно.

Любой метод `H` может вернуть обычное значение или `Promise`. Если вернулся `Promise`, `hcall`
в ядре останавливает текущий процесс так же, как чтение из пустого канала, и после settle
повторяет тот же вызов уже с готовым результатом (или ошибкой) из кэша; сам метод хозяина
вызывается один раз. Это и есть механизм для асинхронного браузерного хозяина (консоль,
OPFS, File System Access) без потоков wasm и `SharedArrayBuffer`. Ошибки хозяин кидает как
`Error` с полем `code` (`ENOENT`, `EACCES`, ...); ядро переводит их в `errno`.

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
  `chmod(path, mode:int) -> 0|-1`, `fsync(fd) -> 0|-1`, `fdatasync(fd) -> 0|-1`,
  `ftruncate(fd, n) -> 0|-1`, `fchmod(fd, mode) -> 0|-1`, `creat(path, mode) -> fd|-1`,
  `isatty(fd:int) -> 0|1`, `dup(fd) -> fd|-1`, `dup2(old, new) -> fd|-1`,
  `fcntl(fd, cmd, arg) -> int`, `ioctl(fd, req, arg) -> int`, `mkstemp(template:ptr) -> fd|-1`,
  `utimes(path, times) -> 0|-1`, `utime(path, times) -> 0|-1`, `symlink(target, link) -> 0|-1`,
  `fchown(fd, uid, gid) -> 0|-1`, `link(old, new) -> 0|-1`. Расширения `fcntl`, которых
  ждёт порт busybox из `vos`: `fcntl(fd, 1778, mask)` меняет и возвращает старый `umask`
  процесса (наследуется при `fork` и `exec`), `fcntl(fd, 1777, ms)` опрашивает дескриптор и
  при необходимости останавливает процесс в планировщике до готовности или таймаута,
  `fcntl(fd, 1779, 0)` — `getpgrp()`, `fcntl(fd, 1780, ptr)` — `setpgid()`,
  `fcntl(fd, 1781, ptr)`/`1782` — `tcgetattr`/`tcsetattr`, `fcntl(fd, 1783, ptr)` —
  `TIOCGWINSZ`, `fcntl(fd, 1784, queue)` — `tcflush`. Полная таблица особых номеров и
  строк — ниже.
- `getcwd(buf:ptr, size:int) -> ptr|0`, `chdir(path) -> 0|-1`.
- `realpath(path, resolved:ptr) -> ptr|0`, `readlink(path, buf:ptr, size:int) -> n:int|-1`.
- `opendir(path:ptr) -> ptr|0`, `readdir(dir:ptr) -> ptr|0`, `closedir(dir) -> 0|-1`.
- `mmap(addr, len, prot, flags, fd, off) -> ptr|-1` и `munmap(addr, len) -> 0|-1`:
  только анонимные (`MAP_PRIVATE|MAP_ANONYMOUS`) и файловые `MAP_PRIVATE` (содержимое
  читается в память), из статической области хозяина в линейной памяти (отдельно от
  `malloc` из `wasm_libc.c`); `MAP_SHARED` и `MAP_FIXED` дают `EINVAL`.
- `getenv(name) -> ptr|0` — указатель на строку в арене хозяина (освобождать не нужно).
  Арена хозяина переиспользуется: цикл из миллиона `getenv` не увеличивает память
  (гейт `tests/pygen/scratch_loop_check.py`); `strerror`/`strsignal` теперь берутся из
  таблиц в `wasm_libc.c` и в хозяина вообще не выходят.

**Процесс, окружение, время.**
- `getpid() -> int`, `getppid() -> int`, `getuid() -> int`, `geteuid() -> int`,
  `getgid() -> int`.
- `getpwuid(uid:int) -> ptr` — `struct passwd` в арене хозяина (`pw_name`, `pw_uid`, `pw_gid`).
- `getrusage(who:int, buf:ptr) -> 0|-1` — пишет 144 байта, `ru_maxrss` — RSS процесса в КиБ.
- `sysconf(name:int) -> int` — для 8 (`_SC_PAGESIZE`) даёт 4096, иначе `-1`.
- `system(cmd) -> status:int` — в node запускает `child_process.spawnSync(cmd, {shell:true})`
  и ждёт завершения; `kill` к своему pid из этой оболочки доставляется зарегистрированному
  обработчику сигнала. В браузере такой синхронный запуск невозможен.
- `__wasmgen_popen(cmd, mode) -> fd|-1`, `__wasmgen_pclose(fd) -> status`: обёртки `popen`/
  `pclose` из `wasm_libc.c`. В node это `spawnSync`: режим `r` запускает команду сразу и
  копит stdout (до 256 МиБ), режим `w` копит вход и запускает команду при `pclose`. Не
  потоковый ввод-вывод.
- `exit(code:int)`, `_exit(code:int)` — завершают программу с кодом `code & 0xff`;
  `abort() ->` код 134.
- `atexit(fn:ptr) -> 0` — хозяин записывает адрес функции; сейчас `wasmhost.js` его не
  вызывает (буферы `stdio` сбрасывает `__wasmgen_atexit`, который хозяин зовёт по метаданным
  после возврата точки входа).
- `time(tp:ptr) -> сек:int` (пишет i64 по `tp`, если он не 0).
- `gettimeofday(tv:ptr) -> 0` — пишет `{sec:int64, usec:int64}`.
- `clock_gettime(clk:int, tp:ptr) -> 0` — пишет `{sec:int64, nsec:int64}`.
- `localtime(tp:ptr) -> ptr`, `gmtime(tp:ptr) -> ptr`, `localtime_r`, `gmtime_r` —
  `struct tm` в арене хозяина; `asctime`, `ctime`, `strftime`, `difftime` — там же.
- `mktime(tp) -> time_t` и `clock() -> clock_t` реализованы.
- `nanosleep(req, rem)`, `sleep(sec)`, `usleep(usec)`: у модуля с копируемым стеком
  (`--copy-stack`) процесс останавливается в планировщике до `wakeAt`; в пакетном режиме
  виртуальное время перескакивает к ближайшему сроку, в интерактивном идёт реальное время.
  Без копируемого стека `nanosleep` спит через `SharedArrayBuffer` + `Atomics.wait` (если
  они есть), а `sleep`/`usleep` сразу возвращают 0. `sched_yield() -> 0`.
- `fork() -> pid`, `execve/execv/execvp`, `wait/waitpid`, `pipe(fds)`, `dup/dup2` реализованы.
  `fork` (нужен модуль с `--copy-stack`, иначе `ENOSYS`) копирует только достижимую память
  родителя: статические данные, занятые страницы арены `malloc` по маске, живой стек,
  теневой стек и арену хозяина. Родитель и потомки планируются кооперативно в
  `tools/wasmproc.js`; `exec` загружает другой wasm-модуль в тот же процесс. Блокирующее
  чтение из пустого канала, запись в полный канал, `waitpid`, `poll` через `fcntl` и
  `sleep` останавливают процесс, и планировщик пускает другой.

**stdio, ошибки, числа.**
- `__errno_location() -> ptr` — адрес 8-байтовой ячейки `errno`.
- `isatty(fd:int) -> 0|1`.
- `setvbuf(stream, buf, mode, size) -> 0`, `setbuf(stream, buf) -> 0`,
  `setlinebuf(stream) -> 0` — заглушки: буферизация целиком в `wasm_libc.c`.
- `strerror(code:int) -> ptr` — остаётся в интерфейсе ядра для модулей без `wasm_libc.c`;
  в собранных программах `strerror`/`strsignal` берутся из таблиц в `wasm_libc.c` и хозяина
  не вызывают.
- `strtod(s, endp:ptr) -> f64`, `strtold(s, endp) -> f64`, `strtof(s, endp) -> f64`,
  `atof(s) -> f64`.

**Сигналы.**
- `signal(sig, handler) -> ptr`, `sigaction(sig, act, oldact) -> int`,
  `sigemptyset(set)`, `sigfillset(set)`, `sigaddset(set, sig)`, `sigdelset(set, sig)`,
  `sigismember(set, sig)`, `sigprocmask(how, set, oldset)`, `kill(pid, sig)`,
  `__libpy_raise(sig)`. Поддерживаются `SA_RESTART`, `SA_NODEFER`, `SA_RESETHAND`,
  маска из `sigaction` и ожидающие заблокированные сигналы. `kill` к своему pid и
  `__libpy_raise` доставляют сигнал синхронно, вызывая обработчик из wasm; для чужих pid —
  `process.kill`. Внешние сигналы через `process.on` доставляются, когда управление
  вернётся в цикл событий node, — посреди непрерывного счёта wasm их быть не может.
  `SIGKILL`/`SIGSTOP` и `sigaction` с обработчиком без `SA_RESTART` не поддерживаются.
- **Ctrl-C (SIGINT) и группы процессов.** У каждого процесса ядра есть `pgid` (по умолчанию
  pid). `port.c` спрашивает `getpgrp()` через `fcntl(0, 1779, 0)` и ставит группу
  `setpgid(p, g)` через `fcntl(0, 1780, &int[2]{p,g})`; патч `vos/programs/busybox/busybox.diff`
  кладёт фоновые задания (`&`) в отдельную группу. В терминальном режиме Ctrl-C приходит
  байтом `\x03` в `wasmterm.js`, который вызывает доставку SIGINT; без терминала
  (`WASMGEN_INTERACTIVE=1`) `wasmhost.js` слушает `SIGINT` node. Когда все процессы спят
  (ожидание канала, `waitpid`, `poll`, `sleep`, чтение терминала), ядро уступает цикл
  событий node и шлёт SIGINT всей группе переднего плана, включая саму оболочку; что делать
  с сигналом, решает каждый процесс (обработчик/trap или действие по умолчанию), поэтому
  `sh -c 'sleep 5; echo нет'` умирает, а `trap 'echo caught' INT; ...` ловит сигнал.
  Фоновые задания в своей группе не трогаются. Проверено в `busybox_sh_check.py`:
  интерактивные `sleep 5`, конвейер и вложенная `sh` — 3/3; `sh -c` без trap умирает, с
  trap печатает `caught` и `after`; `sleep 2 &` переживает Ctrl-C и оболочка потом
  дочитывает `wait` (код 7 и `started/alive/done`). В vm-гейте проверены Ctrl-C на
  приглашении, прерывание `cat`, смерть `sh -c`, trap и сохранность фонового задания.
  Ограничение: полноценного управления заданиями и терминальных
  `TIOCSPGRP`/`TIOCGPGRP`/`TIOCSWINSZ` нет; асинхронно прервать непрерывный счёт wasm (без
  вызова хозяина) нельзя.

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

#### Особые номера и строки договора с `port.c`

Порт busybox из `vos/programs/busybox/port/port.c` договаривается с ядром о нескольких
особых значениях. Полная таблица, чтобы браузерный слой реализовал их так же:

| где в `port.c` | что видит ядро | что делает ядро |
|---|---|---|
| `poll()` | `fcntl(fd, 1777, ms)` | синхронно/с остановкой опрашивает дескриптор: для pipe — есть данные или закрыты писатели (при чтении) либо есть место или закрыты читатели (при записи); для остальных дескрипторов сразу готов; `ms == 0` — без ожидания, `ms < 0` — ждать без таймаута; возвращает `1` (готов) или `0` (таймаут) |
| `umask()` | `fcntl(0, 1778, mask)` | меняет `procUmask` процесса на `mask & 0777` и возвращает старый; наследуется при `fork`/`exec`, применяется при `open`/`mkdir` |
| `getpgrp()` | `fcntl(0, 1779, 0)` | возвращает `proc.pgid` (по умолчанию `pid`) |
| `setpgid(p, g)` | `fcntl(0, 1780, ptr)` | читает два `int32` `[pid, pgid]`; `pid == 0` — текущий процесс, `pgid == 0` — его pid; возвращает `0` или `-1` с `ESRCH` |
| `sigsuspend()` | `waitpid(-1, &st, 0x1000000)` | особый флаг `SIGSUSPEND`: ждёт изменения состояния любого ребёнка, не забирая его статус, и возвращает `-1` с `EINTR`, чтобы оболочка вызвала обработчик SIGCHLD; при отсутствии детей или ожидаемых событий сразу `EINTR`, без `--copy-stack` — `EAGAIN` |
| `link(a, b)` | `symlink("\x01hard:" + a, b)` | строковый префикс `\x01hard:` превращается в настоящую жёсткую ссылку: ядро зовёт `H.link(a, b)` (в файловой машине — `linkSync`, в тестовой памяти — тот же объект inode) |
| `tcgetattr(fd, t)` | `fcntl(fd, 1781, ptr)` | если `H.isatty(fd)`, пишет 60 байт `struct termios` из `wasmterm.js`; иначе `ENOTTY` |
| `tcsetattr(fd, opt, t)` | `fcntl(fd, 1782, ptr)` | если `H.isatty(fd)`, применяет `struct termios` (режимы, скорости, спецсимволы) к терминалу; иначе `ENOTTY` |
| `ioctl(TIOCGWINSZ)` | `ioctl(fd, 0x5413, arg)` | если `H.isatty(fd)`, пишет `struct winsize` (`rows`, `cols` как `uint16`); иначе `ENOTTY` |
| `ioctl(TIOCGWINSZ)` | `fcntl(fd, 1783, ptr)` | `TIOCGWINSZ` через `fcntl` (реализация `port.c`): `H.ttySize(fd)` → `{rows, cols}`; не терминал — `ENOTTY` |
| `tcflush(fd, q)` | `fcntl(fd, 1784, queue)` | сбрасывает очередь ввода (`TCIFLUSH`/`TCIOFLUSH`) и/или вывода терминала; не терминал — `ENOTTY` |

#### Методы объекта `H` (весь интерфейс с хозяином)

Это список для будущего браузерного слоя. `tools/wasmhost.js` реализует его на node;
`tests/pygen/wasmcore_vm_check.js` — на файлах в памяти. Любой метод может вернуть
`Promise` (тогда процесс останавливается, см. выше). `stat`/`lstat`/`fstat` возвращают
объект вида `{mode, ino, nlink, uid, gid, size, atimeMs, mtimeMs, ctimeMs, isFile(),
isDirectory(), isSymbolicLink(), isCharacterDevice()}`; `readdir` — массив
`{name, isFile(), isDirectory(), isSymbolicLink()}`.

- файлы и каталоги: `open(path, flags, mode) -> handle`,
  `close(fd) -> 0`, `read(fd, buf, off, len, pos) -> n`,
  `write(fd, buf, off, len, pos) -> n`, `fstat(fd)`, `stat(path)`, `lstat(path)`,
  `access(path, mode)`, `unlink(path)`, `rename(a, b)`, `mkdir(path, mode)`,
  `rmdir(path)`, `chmod(path, mode)`, `fsync(fd)`, `fdatasync(fd)`,
  `ftruncate(fd, n)`, `fchmod(fd, mode)`, `fchown(fd, uid, gid)`,
  `utimes(path, at, mt)`, `realpath(path)`, `readlink(path)`, `symlink(target, path)`,
  `link(a, b)`, `readdir(path)`, `readFile(path) -> bytes`,
  `readHead(path, n) -> bytes`;
- процесс и окружение: `getuid()`, `geteuid()`, `getgid()`,
  `userInfo(uid?) -> {username, uid, gid, homedir, shell}`, `umask() -> int`,
  `randomBytes(n) -> bytes`, `memoryUsageRss() -> bytes`,
  `writeStderr(bytes)`, `strerror(code) -> string`, `exit(code)`;
- терминал: `isatty(fd) -> bool`, `ttySize(fd) -> {rows, cols} | null`,
  `writeTerminal(fd, bytes) -> n|-1`;
- API ядра для браузерного слоя: `core.feedTerminal(bytes)` (байты ввода в дисциплину
  строки; `Uint8Array`/`Array`/строка), `core.endTerminal()` (EOF от хозяина),
  `core.resizeTerminal(cols, rows)` (от `TIOCGWINSZ`) и `core.terminal()` (снимок состояния
  для отладки/теста). Дисциплина строки — в `tools/wasmterm.js`: `ICANON`/`ECHO`/`ISIG`/
  `IEXTEN`, `ECHOCTL`/`ECHOE`, `VINTR`/`VEOF`/`VERASE`, очереди ввода/вывода; хозяин только
  подаёт байты и забирает вывод.
- время: `now() -> ms`, `hrtimeNs() -> bigint`, `sleep(ms) -> Promise|любое`,
  `sleepSync(ms)`;
- сигналы: `watchSignal(num, cb) -> bool`, `unwatchSignal(num, cb)`,
  `killSelf(sig)`, `installSigint(cb)`;
- программы и процессы: `findProgram(name) -> null | {moduleBytes, modulePath, name, applet}`;
  `materializeElf(absPath, cwd) -> bytes | null`;
  `spawn(cmd, {shell, mode, input}) -> {status, signal, signalNumber, stdout, stderr}`;
  `runSystem(cmd, pid, active) -> {status, signal, signalNumber, signals}`.

`findProgram` — реестр программ, который даёт хозяин: имя (base name) → модуль wasm и,
если это busybox, имя апплета. Ядро само решает, где искать: при `exec` по имени сначала
спрашивает реестр, и только если имени там нет, ищет настоящий исполняемый файл с битом `x`
в `PATH`; `#!`-скрипты и ELF-файлы (если хозяин дал `materializeElf`) тоже поддерживаются.
Это позволяет не держать в файловой машине `/usr/bin/cat` только ради того, чтобы `cat`
нашёлся.

**Что граница ещё не покрывает.** Все импорты собранных `busybox.wasm`, `sqlite3.wasm`,
`ffmpeg.wasm` и `tcc.wasm` хозяином покрыты. Жёсткие ссылки сделаны через префикс
`\x01hard:` (см. таблицу выше), базовые группы процессов есть (`getpgrp`/`setpgid`, Ctrl-C
не трогает фон). Из POSIX-вызовов, которые могут встретиться другим программам, пока нет
`mkfifo` (этого апплета нет и в конфигурации busybox), полноценного управления заданиями и
терминальных `ioctl`/`TIOCSPGRP`/`TIOCGPGRP`; `fork` требует модуля с копируемым стеком
(`--copy-stack`); `scanf/sscanf` и регулярные выражения живут в `wasm_libc.c`.

**Как устроены несколько процессов, fork/waitpid, блокирующее чтение и сигналы.**
`SharedArrayBuffer` на чужой странице обычно недоступен, поэтому нет ни потоков wasm, ни
`Atomics.wait`; переключение процессов идёт только через остановку и сохранение стека.
Сделано так:
1. **Один процесс на один стек.** Пока процесс работает, его стек wasm занят и его некому
   сохранить, поэтому переключение возможно только в точках вызова хозяина, где был сохранён
   снимок стека. В node файловые вызовы выполняются синхронно (`fs.*Sync`) и сразу
   возвращаются; в браузере асинхронный хозяин (Promise из метода `H`) тоже останавливает
   процесс (см. выше).
2. **`fork`/`exec`/`waitpid`.** `fork` создаёт новый экземпляр wasm-модуля, копирует туда
   статические данные, изменённые страницы кучи, стек и теневой стек, и заводит запись в
   таблице процессов (`tools/wasmproc.js`). Родитель получает pid, ребёнок — 0. `exec`
   подменяет процесс другим wasm-модулем (`findProgram`, настоящий файл с битом `x`, `#!` или
   ELF через `materializeElf`). Блокирующее чтение из пустого канала, запись в полный канал,
   `waitpid`, `poll` и `sleep` останавливают процесс (`proc.suspend`), планировщик пускает
   другого.
3. **Блокирующее чтение из канала и `waitpid`** без `SharedArrayBuffer`/`Atomics.wait`
   делаются приостановкой стека wasm. JSPI (`WebAssembly.Suspending`/`WebAssembly.promising`)
   умеет приостановить стек, но не копирует его: он не даёт снимка и повторного запуска из
   одной точки. Поэтому `fork`, который возвращается дважды посреди C-функции, на одном JSPI
   не сделать, а оболочка busybox держится именно на `fork`. **Выбранный путь для vos.js —
   копируемый стек в линейной памяти** (Asyncify-подобный трансформ wasm), описанный в 2.12;
   `tools/build_wasm.sh` включает `--copy-stack` для `busybox.wasm`. JSPI остаётся дешёвым
   вариантом для приостановки без `fork`.
4. **Сигналы** при синхронном планировщике доставляются только в точках вызова хозяина:
   ядро держит у каждого процесса маску ожидающих сигналов и проверяет её в начале каждого
   импорта (и, при необходимости, в дополнительных точках между вызовами сгенерированного
   кода); обработчик вызывается, только когда стек этого процесса наверху. Асинхронного
   прерывания посреди чистой арифметики без таймера/потоков быть не может. Внешние сигналы
   из node (`process.on`) доставляются, когда управление вернётся в цикл событий. В
   `wasmcore.js` сигналы реализованы синхронно (см. 2.11).

### 2.12. Замер: копируемый стек против JSPI

Прототип в `tools/wasmmat.py` (флаг `--copy-stack`, по умолчанию выключен) сохраняет
локальные переменные функций в теневой стек в линейной памяти при входе/выходе и вокруг
IR-вызовов: в модуле появляются глобалы `__cs_top = 5`, `__cs_cur = 6`, `__cs_saved_top = 7`,
`__cs_suspend = 8`, размер копируемого стека `CS_SIZE = 1 << 20`. При приостановке стек
остаётся в линейной памяти, его можно снять копией `memory.buffer` и возобновить несколько
раз из одной точки. На образце `/tmp/cswork/cs_sample.c` (рекурсия с вызовом `__cs_pause`)
прямой запуск даёт код 236; запуск с приостановкой возвращает 0 и сохраняет стек
(`__cs_top - __cs_saved_top = 224`), а два последовательных возобновления из одного снимка
дают 236 и 236. `wasm-validate` на модулях с `--copy-stack`
проходит.

Цена на готовых программах (sqlite3 — 30000 строк из `WITH RECURSIVE`, индекс и два запроса
из `/tmp/csbench/test.sql`; tcc — самосборка `tcc.c` с целью x86-64 и флагами из
`tests/pygen/selfhost_wasm.sh`; три прогона каждого варианта):

| что | обычный wasm | `--copy-stack` | замедление | размер модуля |
|---|---|---|---|---|
| sqlite3 | 0,482 / 0,487 / 0,502 с | 0,796 / 0,905 / 1,134 с | медиана 0,487 → 0,905 с, ~1,86× | 5 520 066 → 11 959 829 байт (2,17×) |
| tcc.c → tcc.o | 0,466 / 0,481 / 0,496 с | 0,606 / 0,658 / 0,675 с | медиана 0,481 → 0,658 с, ~1,37× | 1 557 875 → 3 281 601 байт (2,11×) |
| `build/tcc.elf` | — | — | — | 1 019 931 → 2 151 982 байт (2,11×) |
| `build/sqlite3.elf` | — | — | — | 5 127 766 → 10 720 917 байт (2,09×) |

Вывод: для vos.js брать копируемый стек в линейной памяти, несмотря на ~1,4–1,9×
замедление и ~2,1× размер модуля, потому что без копирования стека нет `fork`. В самом
`wasmmat.py` флаг по-прежнему выключен по умолчанию; `tools/build_wasm.sh` включает его для
`busybox.wasm`, потому что оболочка busybox держится на `fork`.

### 2.13. Замер: `--yield-loops N` (остановить счётный цикл)

Флаг `--yield-loops N` (требует `--copy-stack`; по умолчанию `0`, выключен) вставляет в
конец каждого блока с обратным переходом (на блок с номером не больше текущего) вычитание
из глобала `__loop_budget`. Когда он доходит до нуля, бюджет восстанавливается в `N`, в
`pc` кадра пишется заголовок цикла, кадр сохраняется в теневом стеке и вызывается импорт
`__wasmgen_yield`; хозяин (`tools/wasmcore.js`) делает `proc.suspend('quantum')`,
планировщик отдаёт управление циклу событий (`setImmediate` в node) и возобновляет процесс
с заголовка цикла. При включённом флаге копируемый стек (`cs_active`) включается во всех
функциях, потому что теперь и функция без исходных вызовов может приостановиться на
обратном переходе. Это не прерывание произвольного счёта: развёрнутый цикл без обратных
переходов и одна итерация длиннее бюджета останавливаются только в следующей точке вызова
хозяина. Цена и выигрыш — только возможность прервать/Ctrl-C и отдать управление между
итерациями; семантика и вывод не меняются.

**Без `--yield-loops` (по умолчанию) соседний процесс при чистом счёте управления не
получит.** Пока wasm-код считает и не зовёт хозяина (цикл `while :; do :; done`, фаза
сравнений `sort`, `awk`), ни планировщик, ни таймер хозяина, ни Ctrl-C не работают: они
проверяются только между вызовами хозяина или на выходе из wasm. Это не ошибка
планировщика, а следствие однопоточного выполнения без `SharedArrayBuffer`/`Atomics.wait`.
С флагом обратные переходы циклов сами возвращают слайс.

Замер (медиана трёх прогонов; вывод всех вариантов совпал побайтово: объект tcc
2 150 233 байта, sqlite stdout `30000|450015000` и `row-12345-abcdefgh`, вывод sort и
md5sum одинаков. «Перерыв» — самый долгий промежуток между тиками таймера хозяина
`setInterval(..., 5)` внутри процесса node):

| вариант | перерыв, `seq 200000 \| sort -rn` | перерыв, `sort -rn in100k.txt` | tcc.c → tcc.o, с | sqlite3, с | sort 100000, с | md5sum, с | busybox.wasm, байт |
|---|---|---|---|---|---|---|---|
| `--copy-stack` (N=0) | 958 мс | 933 мс | 0,946 | 0,794 | 0,969 | 0,131 | 6 599 750 |
| N=10 000 | 76 мс | 50 мс | 1,046 | 0,833 | 1,115 | 0,136 | 7 631 558 |
| N=100 000 | 76 мс | 73 мс | 0,987 | 0,832 | 1,005 | 0,140 | 7 631 558 |
| N=1 000 000 | 75 мс | 122 мс | 1,035 | 0,964 | 1,008 | 0,138 | 7 631 558 |

Для проверки выбрано `N=100000` (`tools/build_wasm.sh ... busybox-yield`): на точном
сценарии из замечания перерыв падает с ~958 мс до ~76 мс, на файле из 100000 строк — до
~73 мс, а накладные расходы составляют ~4–7% времени (против ~15% у N=10000). Флаг
по-прежнему выключен по умолчанию; включать ли его в vos.js, решается по этим числам.

В vm-гейте отдельно измерен самый долгий перерыв между тиками таймера хозяина
(`setInterval(..., 5)`, без `SharedArrayBuffer` и node-глобалов): на
`yes | cat | head -c 2000000 > /dev/null` — **47 мс** (35 тиков),
на `seq 200000 | sort -rn > /dev/null` — **979 мс** (24 тика). Во втором случае
основное время занимает чистый счёт сравнений в wasm без вызовов хозяина, поэтому
таймер не тикает, пока планировщик не получит управление; с `--yield-loops 100000`
циклы сортировки сами возвращают слайс (см. таблицу выше).

Проверка прерывания `awk 'BEGIN{while(1)i++}'` под SIGINT в busybox с
`WASMGEN_INTERACTIVE=1`: без флага процесс висит дольше 2 с и снимается только `kill`; с
`--yield-loops 10000` завершается кодом 130.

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
   `malloc`, точный `printf`, `scanf`, `stdio`, `getopt`, `strto*`, `qsort`, `regcomp/
   regexec/regerror/regfree`; `setjmp`/`longjmp` сделаны через активации хозяина, VLA
   поддержаны (см. 2.8). Синхронная доставка сигналов, `mmap`, каталоги, время, `popen`,
   `fork`/`exec`/`waitpid`/`pipe` и планировщик процессов сделаны в хозяине (2.11, 2.12).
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

Последний прогон (wasm-гейты на node 22):
**`wasm gates passed: 57`**, 0 FAIL, скрипт выходит с кодом 0. Прошли все гейты, в том числе:
- 9 чистых гейтов в wasmtime через `tools/wasmpy.py`: `return42`, `arith1`, `alu2`, `ctl`,
  `fuzz`, `mem`, `call`, `align`, `flt`;
- `qsort (200000: descending, equal, sawtooth, random)`, `getcwd/free and malloc fuzz
  (hf.c, hf8.c, 200000 ops)`, `malloc debug: bad free reported at once`,
  `million getenv/strerror/strsignal: no scratch growth`;
- `--yield-loops: loop budget yields, output as gcc`;
- `busybox applets vs native`, `busybox sh: pipes, fork, wait, trap, 200 processes,
  scheduler yielding vs native` (74/74 базовых, 42/42 mysh, 3/3 сценарных с
  `--yield-loops`, Ctrl-C в счётном цикле), `ffmpeg ppm->bmp vs build/ffmpeg.py`,
  `busybox sh: sqlite3, tcc, ffmpeg by PATH`,
  `wasm core in vm (no node globals, in-memory fs)` (27/27 проверок, включая терминал
  и три проверки планировщика с `--yield-loops`), `procs (fork/exec/pipe/dup2/waitpid)`;
- `fuzz, whole program`, `goto 0..3`, `setjmp (exit 3)`,
  `setjmp_ub: 3 compile errors, 3 traps`;
- программы с библиотекой C: `names`, `errno`, `dead`, `cond`, `exits`, `opt`, `inline`,
  `files`, `files, stdout to a full disk`, `volatile (exit 80)`, `ainline`, `getopt`,
  `getopt_own`, `frame_ends`, `frame_outside`, `noreturn (exit 7)`, `paren_str`, `ladder`,
  `link: objects, library, partial link`;
- `libc_cmp (exit 3)` и fuzz библиотеки: `printf/strtol/strings fuzz` против gcc на
  случайных форматах, числах и граничных значениях с постоянным зерном;
- `posix`, `signals`, `scanf`, `scanf: a missing pointer`, `regex`;
- VLA: `vla: vla.c, stack.c, 7 UB cases, 17 jumps as gcc`, `vla fuzz`;
- selfhost: `selfhost wasm: hello.o, tcc.o (721970 bytes), foldub.o, target PY tcc.o`;
- `tests2`: gate 119/121 PASS, 2 известных FAIL в `tests2.wasm.fail`:
  `124_atomic_counter` и `144_tls` (оба — `pthread_create` не поддержан в node без
  потоков/`SharedArrayBuffer`). Ещё 2 теста вне `tests2.pass` дают `ERR compile`
  (`90_struct-init`, `119_random_stuff`).

Запуск в node без Python (все гейты с библиотекой C идут так):
```
python3 tools/wasmmat.py prog.elf -o prog.wasm
../tools/node tools/wasmhost.js prog.wasm [аргументы]
```
`wasmhost.js` требует только стандартный модуль node; ядро `wasmcore.js`/`wasmproc.js`
не требует ничего и гоняется в `vm` без node-глобалов (гейт `wasmcore_vm_check.js`);
Python нужен лишь для `wasmmat.py`
(как и раньше, сам материализатор остаётся на Python). `wasmmat.py` проверен на Python 3.12
(3.12.3) и не требует `wasmtime`: `build/tcc.elf` даёт байт в байт тот же wasm, что на 3.13,
в том числе с `--copy-stack`; `build/ffmpeg.elf` тоже материализуется (13 204 633 байта).
`wasmtime` нужен только `tools/wasmpy.py` для чистых гейтов.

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

### busybox и ffmpeg в node без Python

`busybox.elf` и `ffmpeg.elf` в `build/` уже слинкованы с LibPy, поэтому для wasm они
перелинкованы по рецептам `vos/programs/busybox` и `vos/programs/ffmpeg` (исходники из
`build/src`, без сети) с `wasm_libc.o` перед `libpy.a` и материализованы `tools/wasmmat.py`.
Проверки — `tests/pygen/busybox_wasm_check.py` и `tests/pygen/ffmpeg_wasm_check.py`:

- busybox (`busybox.wasm`, 3 065 995 байт): **`busybox applets: 82/82 match native (stdout
  and exit code)`** против `build/busybox.native`; среди команд `ls`, `cat`, `sed`, `awk`,
  `grep`, `sort`, `uniq`, `md5sum/sha*`, `wc`, `head/tail/cut/tr`, `find`, `diff`, `tar`,
  `gzip`, `cp/mv/rm`, `bc` и другие, которым не нужен `fork`;
- ffmpeg (`ffmpeg.wasm`, 13 742 501 байт): **`ffmpeg ppm->bmp: 2/2 byte-identical to
  build/ffmpeg.py`** — масштабированный 8×8 BMP (246 байт) и исходный 16×12 BMP (630 байт).

Оболочка busybox проверяется отдельно (`tests/pygen/busybox_sh_check.py`): **`busybox sh:
74/74 match native (stdout and exit code)`** — 32 базовых сценария (каналы, fork, wait,
trap, here-doc, xargs, find -exec, 200 процессов, сортировки, `sh` и `sh -i` из stdin-канала,
`sh script.sh`, umask, read), 42 сценария `mysh.py` (включая 300 процессов, 2 МБ через
канал, gzip/tar/awk), **`ctrl-c: 3/3`** (SIGINT переднему плану при `sleep`, конвейере и
вложенной `sh`; код возврата и вывод как у родной оболочки), **`ctrl-c: background job
survives`** (`sleep 2 &` в своей группе переживает SIGINT), а также `ctrl-c: sh -c dies`
(`sh -c 'sleep 5; echo нет'` умирает с кодом 130 и не печатает `нет`) и `ctrl-c: trap in
sh -c` (`trap 'echo caught' INT; sleep 5; echo after` печатает `caught` и `after`).

Терминал через настоящий pty проверяет `tests/pygen/wasmterm_pty_check.py` (приглашение,
стрелки/история, Tab, Backspace, Ctrl-C на приглашении и во время команды, Ctrl-D, `stty`
и размер окна, `less`, `vi` с `:wq`). В этом окружении `/dev/ptmx` и `/dev/pts`
отсутствуют, поэтому гейт печатает
`SKIP pty: no pseudo-terminal available in this environment: out of pty devices` и не
засчитывается как прохождение. Та же дисциплина терминала проверена без pty в vm-гейте
`wasmcore_vm_check.js` — 11 строк терминальных проверок (приглашение, эхо, backspace,
история, Tab, Ctrl-C на приглашении, Ctrl-C во время `cat`, Ctrl-D, `stty size`, `stty -a`,
`less`, `vi :wq`, Ctrl-C для `sh -c` без trap и с trap, сохранность фонового задания), всего
27/27 проверок vm-гейта (включая три проверки планировщика с `--yield-loops 100000`) и
замером перерывов таймера хозяина.

В `busybox_sh_check.py` сценарий `sh -i from pipe` запускается с `PS1=""`, а в Ctrl-C
сравнивается вывод команд (`alive`, `started/alive/done`, `caught/after`), а не приглашение:
wasm-сборка busybox включает `FEATURE_EDITING` (нужен для pty), и его `lineedit` печатает
приглашение в stdout, а заданный `build/busybox.native` собран без `FEATURE_EDITING` и
печатает простое приглашение в stderr. Код возврата и вывод команд при этом совпадают.
В pty-гейте сценарий `tab completion` ждёт строку `TAB-CONTENTS` перед следующим
приглашением, а в сценарии `trap INT in the shell` принимается код 0 или 130: родная
busybox после прерванного внутреннего `sh` тоже возвращает 130 из `exit` без аргумента.
Программы по PATH
(`tests/pygen/busybox_programs_check.py`): **`7/7`** — `sqlite3` через канал
(`echo 'select 1;' | sqlite3`), база между запусками, `ffmpeg` ppm→bmp, `tcc -c hello.c`
побайтово с `py-tcc`, `tcc` линкует ELF и `wasmmat` его запускает, а также
`tcc -nostdlib m.c -o a.out && ./a.out` через автоматическую материализацию ELF в cwd
(`WASMGEN_WASMMAT`).

Python-ветка остаётся зелёной: `sh tests/pygen/run.sh` — 106 строк `PASS`, 0 `FAIL`
(включая `tcc-in-Python tests2: 155/155` и selfhost), `python3 vos/src/test.py build/dist` —
`PASS`.

## 5. Что дальше

1. Для vos.js: написать тонкий браузерный слой для `tools/wasmcore.js` по списку методов
   `H` (образец — `tools/wasmhost.js`): файловые операции, время и внешние сигналы там
   станут асинхронными (`Promise` из метода `H` останавливает процесс, ядро уже это умеет;
   OPFS/File System Access). Ядро и планировщик уже без `require()` и не знают про файлы.
2. Доделать в хозяине `mkfifo` и полноценные группы процессов/терминальные `ioctl`
   (`TIOCSPGRP`/`TIOCGPGRP`): `link` и базовые группы (`getpgrp`/`setpgid`, Ctrl-C не
   задевает фон) уже есть.
3. Убрать Python из пути сборки в браузере (Pyodide 0.27.2, Python 3.12): `wasmmat.py`
   уже работает на 3.12 и без `wasmtime`, `tcc.pyz` и `wasmmat` в Pyodide дают тот же wasm
   байт в байт.
4. Дать `tcc.wasm` заголовки и библиотеку для обычных `#include <stdio.h>`: сейчас
   `tcc -nostdlib m.c -o a.out` работает (ELF в cwd материализуется на exec), но без
   заголовков и `libc.a` программа не может звать `printf`. Можно положить `libpy/include` и
   `wasm_libc.o` в каталог tcc и прописать `CONFIG_TCCDIR`.
5. `tools/wasmpy.py` (второй судья) пока не поддерживает `__fidx_call` — вызов
   хозяйской функции через указатель; на чистых гейтах это не встречается, а программы с
   libc гоняются в node.
