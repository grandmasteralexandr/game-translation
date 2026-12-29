# gametl: перевод игр через LLM

По умолчанию переводит с английского на русский через локальную модель на `localhost:8085`.
Нужен Python 3.11+. Для Unity ещё программа `7z` (`sudo apt install p7zip-full`) и пакет UnityPy:

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-unity.txt
```

## Как пользоваться

Откройте Claude Code в этой папке и напишите: «переведи игру /путь/к/игре».
Агент работает по инструкции из `.claude/skills/translate-game`.

То же вручную:

```bash
python3 -m gametl ping                  # отвечает ли LLM
python3 -m gametl detect  /путь/к/игре  # какой движок
python3 -m gametl extract /путь/к/игре  # создать проект projects/<имя>
python3 -m gametl translate <имя>       # можно прервать и продолжить
python3 -m gametl stats <имя>           # расход токенов и цена в облаке
python3 -m gametl show <имя> --status failed
python3 -m gametl apply <имя>           # записать в игру
python3 -m gametl restore <имя>         # вернуть оригинал
python3 -m gametl pack <имя>            # zip с переводом и инструкцией для других
```

Качество сильно зависит от `glossary.csv` (имена и термины) и `style.md` (тон, пол персонажей) в папке проекта.

## Игры для Windows

Переводить можно прямо на Linux: подключите диск Windows и укажите папку игры на нём. Если диск открывается
только для чтения, отключите в Windows быстрый запуск. После `apply` перезагрузитесь и играйте, модель уже не нужна.

## Движки

| Движок | Состояние |
|---|---|
| Ren'Py | готов, включая `.rpa` и `.rpyc` |
| RPG Maker MV/MZ | готов |
| Unity (Mono и IL2CPP) | готов: словарь и плагин XUnity.AutoTranslator |
| Unreal 4/5 | готов для игр с таблицами `.locres` |
| остальные | агент пишет экстрактор, обмен через `import` и `export` (JSONL) |

## Модели и языки

Провайдеры описаны в `config.toml`, личные настройки кладите в `config.local.toml`:

```bash
export OPENROUTER_API_KEY=...
python3 -m gametl translate <имя> --provider openrouter --model <модель>
export OPENCODE_API_KEY=...
python3 -m gametl translate <имя> --provider zen --model <модель>
```

`stats` показывает, сколько тот же перевод стоил бы на облачных моделях. Цены каждый раз берутся с OpenRouter,
список моделей задаётся в `config.toml`, раздел `[stats]`.

Языки: `extract ... --source Japanese --target Russian`.

## Тесты

```bash
python3 -m unittest
```
