# vos: виртуальная ОС внутри одного Python

Нужен CPython 3.13 (64 бита, обычная сборка), только стандартная библиотека. Программы хозяина не запускаются.

    python3 vos.pyz 'ls -la | wc -l'         команда; файлы остаются в ./vos.tar
    python3 vos.pyz -s work.tar 'cc a.c -o a && ./a'
    python3 vos.pyz -n 'echo hi'             ничего не хранить
    python3 vos.pyz --put x.jpg --get y.bmp 'ffmpeg -i x.jpg y.bmp'
    python3 vos.pyz --get y.bmp=results/     вынуть файл в другую папку
    echo 1 2 | python3 vos.pyz -i './a'      отдать команде свой вход
    python3 vos.pyz --list                   пакеты

Из Python:

    import sys; sys.path.insert(0, "vos.pyz")
    import vos
    s = vos.Session("work.tar")
    s.write("a.c", text)
    r = s.run("cc a.c -o a && ./a", stdin="1 2\n")     # r.code, r.out, r.err, r.text, r.errors
    s.read("out.bin")

- Пакеты `*.vpk` кладутся рядом с `vos.pyz`; программа читается при первом запуске.
- Сессия: обычный tar с тем, что изменилось; туда же ложится байткод программ, собранных tcc. Живут файлы и текущий
  каталог. `export` живёт до конца команды (постоянное: `s.env`). Фоновые задачи кончаются вместе с командой.
- Одну сессию двум процессам сразу не давать: второй получит ошибку и не запишется.
- Это не защита от злого кода. Чужой файл сессии открывать нельзя: в нём байткод.
- Где берут только текст: `mktext.py ПАПКА КУДА` делает `vos_base.py` и `*.vpk.txt`; пакеты кладутся рядом с базой или в
  `attachments/`.
- Сборка: `build.py`, проверка: `test.py ПАПКА`.
