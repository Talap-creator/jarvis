# Установка Jarvis

Пошаговая инструкция для Windows 10/11, около 10 минут.

## 1. Что нужно

| | |
|---|---|
| Windows 10 или 11 | macOS и Linux в планах |
| Python 3.12 | [python.org/downloads](https://www.python.org/downloads/), при установке отметь **Add python.exe to PATH** |
| Git | [git-scm.com](https://git-scm.com/download/win) |
| Микрофон | лучше гарнитура: голос из колонок не попадает обратно в микрофон |
| Ключ Speko | [platform.speko.ai](https://platform.speko.ai) → **API keys** (Gateway keys), кредиты пополняются в Billing |
| Ключ Anthropic | [console.anthropic.com](https://console.anthropic.com) → **API keys**. Агент работает на Claude Opus 5.5, примерно $0.02–0.10 за задачу |

Отдельно ставить Claude Code не нужно: Claude Agent SDK приносит свою копию.

## 2. Установка

```powershell
git clone https://github.com/Talap-creator/jarvis.git
cd jarvis
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
```

Скрипт создаёт `.venv`, ставит зависимости, скачивает модель «hey jarvis» (около 5 МБ), создаёт `.env` из `.env.example` и выводит список микрофонов.

## 3. Ключи

Открой `.env` и впиши:

```ini
SPEKO_API_KEY=sk_...
ANTHROPIC_API_KEY=sk-ant-...
```

`.env` в git не попадает (он в `.gitignore`). Полезные необязательные настройки:

```ini
JARVIS_WORKSPACE=D:\Projects        # папка, где агент начинает работу
JARVIS_LANGUAGE=ru                  # язык речи (по умолчанию en)
JARVIS_MIC=3                        # номер микрофона из вывода setup
```

## 4. Проверка голоса

```powershell
.\.venv\Scripts\python -m jarvis --selftest
```

Синтезирует фразу через Speko TTS, распознаёт её обратно через Speko STT, задаёт вопрос быстрой модели и печатает, какой провайдер обслужил каждый шаг.

## 5. Запуск

```powershell
.\.venv\Scripts\python -m jarvis
```

HUD откроется на **http://127.0.0.1:8765**. После загрузки в логе появится `wake word armed: say "hey jarvis"`.

- **Без рук:** скажи «Hey Jarvis», дождись сигнала (или говори сразу), скажи просьбу и сделай паузу.
- **Разговор:** после каждого ответа Джарвис ещё ~8 секунд слушает, продолжай без «Hey Jarvis». Тишина завершает разговор.
- **Push-to-talk:** держи **F9** (работает в любом окне) или **пробел** в HUD.
- **Текстом:** строка команд внизу HUD.
- **Стоп:** начни говорить поверх, **Esc**, кнопка **STOP** или скажи «stop».

Стена агентов: **http://127.0.0.1:8765/agents**, удобно на втором мониторе. Без ключей: **/?demo** и **/agents?demo**.

## 6. Перед записью ролика

Стена агентов показывает настоящие промпты твоих сессий Claude Code. Ограничь её:

```ini
JARVIS_AGENTS_ONLY=jarvis,demo-shop     # только сессии из папок с такими именами
JARVIS_AGENTS_WINDOW_MIN=30             # только активные за последние 30 минут
```

## Если что-то не работает

| Симптом | Что сделать |
|---|---|
| В логе **heard nothing**, волна AUDIO плоская | Микрофон выключен или выбран не тот. Проверь кнопку mute на гарнитуре и «Параметры → Система → Звук → Ввод». `python -m jarvis --mics` и `JARVIS_MIC` |
| «Hey Jarvis» не срабатывает | Проверь, что волна двигается, когда говоришь. Каждое срабатывание пишется в лог HUD как `"hey jarvis" heard (0.xx)`; с сильным акцентом понизь `JARVIS_WAKE_THRESHOLD` до `0.3` |
| Срабатывает сам | Подними `JARVIS_WAKE_THRESHOLD` до `0.7` или используй гарнитуру |
| Красная плашка **Voice is off** | Нет или неверный `SPEKO_API_KEY`, после исправления перезапусти |
| Агент пишет **Failed to authenticate** | Нет или неверный `ANTHROPIC_API_KEY` |
| F9 не реагирует | Клавишу перехватило другое приложение или активное окно запущено от администратора. Смени `JARVIS_HOTKEY` |
| Медленные ответы | В HUD видна разбивка STT / LLM / TTS. Обычно тормозит LLM-маршрут; попробуй `JARVIS_FAST_MODEL=auto` |
