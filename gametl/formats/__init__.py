"""Адаптеры движков.

Адаптер: модуль с двумя функциями.
  prepare(proj, opts)  находит файлы с текстом и делает proj.snapshot(...)
  walk(proj, tr)       проходит по текстам и возвращает {путь: новые байты}

Один и тот же walk служит и для извлечения, и для сборки. Для каждой строки он вызывает
tr(source, file=..., kind=..., speaker=..., context=...) и получает перевод либо None.
Адаптеру с INSTALL = True при apply передаётся ещё install=True: вместе с переводом он ставит плагин. При pack добавляется clean=True: набор для чистой игры.
"""

from . import renpy, rpgmaker, unity, unreal

ADAPTERS = {"renpy": renpy, "rpgmaker": rpgmaker, "unity": unity, "unreal": unreal}
