"""Пересобирает engine_literals.bin: хеши строковых литералов .NET и Unity.

Запуск: python3 -m gametl.data.build_engine_literals ПАПКА_Managed [...]
Папки берутся из любых Mono-сборок. Сами строки не хранятся, только 5 байт хеша на каждую.
Новые хеши добавляются к уже собранным.
"""

import sys
from pathlib import Path

from ..formats.unity import ENGINE_LITERALS, dotnet_strings, engine_hash, load_engine_literals

LIBRARIES = ("System", "mscorlib", "netstandard", "Mono.", "Microsoft.", "Unity.", "UnityEngine", "Newtonsoft")

known = set(load_engine_literals())
for folder in map(Path, sys.argv[1:]):
    for dll in folder.glob("*.dll"):
        if dll.name.startswith(LIBRARIES):
            known |= {engine_hash(s) for s in dotnet_strings(dll.read_bytes())}
ENGINE_LITERALS.write_bytes(b"".join(sorted(known)))
print(len(known))
