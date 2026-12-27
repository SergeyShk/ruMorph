# Участие в проекте

Баг-репорты, идеи и пул-реквесты приветствуются. Общаться в issues и пул-реквестах можно по-русски и по-английски.

## Сообщить об ошибке или предложить идею

Откройте [issue](https://github.com/SergeyShk/ruMorph/issues/new/choose) по шаблону. Для ошибки нужны словоформы или код, на которых она проявляется, ожидаемый и фактический результат, версии ruMorph, Python и ОС. Для идеи - какую задачу вы решаете и почему текущих возможностей не хватает.

## Окружение разработки

Проект использует [uv](https://docs.astral.sh/uv/) для управления зависимостями, [maturin](https://www.maturin.rs/) для сборки модуля на Rust и [ruff](https://docs.astral.sh/ruff/) для линтинга и форматирования. Требуются Python 3.11 или новее и [Rust](https://www.rust-lang.org/tools/install) 1.88 или новее.

```bash
git clone https://github.com/SergeyShk/ruMorph.git
cd ruMorph

make deps                   # создать окружение, установить все зависимости и собрать модуль на Rust
make dictionary             # собрать словарь из словаря и корпуса OpenCorpora, слов Викисловаря и трибанков UD
uv run pre-commit install   # хуки: линтеры на коммите, тесты на пуше
```

Модуль на Rust собирается при установке пакета в окружение; `uv run` пересобирает его сам, когда меняются файлы `crates/` или `Cargo.toml`. Словарь `python/rumorph/data/ru.dict` в git не хранится: `make dictionary` скачивает словарь и корпус OpenCorpora (снимки Wayback Machine, копия - датасет [SergeyShk/rumorph-opencorpora](https://huggingface.co/datasets/SergeyShk/rumorph-opencorpora)) и снимок Викисловаря (датасет [SergeyShk/rumorph-wiktionary](https://huggingface.co/datasets/SergeyShk/rumorph-wiktionary) на Hugging Face, делает его `scripts/wiktionary_snapshot.py`) и выгружает их скриптом `scripts/export_opencorpora.py` (слова Викисловаря переводит в лексемы OpenCorpora `scripts/wiktionary.py`), скачивает обучающие части трибанков UD_Russian-Taiga и UD_Russian-GSD закрепленного релиза скриптом `scripts/export_ud.py` (счетчики разметки словоформ для частот разборов) и собирает словарь сборщиком `rumorph-build`, вшивая в него веса контекстной модели `data/ru-context.bin` и модели класса парадигмы `data/ru-paradigms.bin`; `make test` и `make build` делают это сами. Полный список команд - `make help`.

Веса моделей хранятся в git. Модель класса парадигмы выбирает разборы незнакомых строчных слов среди форм из списков окончаний и учится на самом словаре: на его словах, как если бы их в словаре не было, - ее стоит переобучать, когда меняются лексемы словаря. Контекстную модель переобучать нужно, когда меняются теги UD словаря (сборщик тогда откажется вшивать старые веса) или соглашения разметки: `scripts/conventions.py` переписывает разметку Taiga, GSD и Poetry в соглашениях ruMorph и для счетчиков, и для обучения; ее обучение скачивает обучающие и проверочные части трибанков и корпус OpenCorpora с проверкой SHA-256, теги корпуса переводит `rumorph-build tags` (нужен cargo). Модель класса парадигмы учится на словаре без моделей, контекстная - на кандидатах словаря с моделью класса парадигмы (вместо весов контекстной модели сборщику передается `-`), после обучения словарь собирается с обеими. Вместе с весами контекстной модели `train_context.py` пишет `data/ru-context-check.tsv` - разборы предложений проверочных частей с ее вероятностями, с которыми тест сверяет анализатор; если изменились только лексемы или частоты словаря, файл пишет заново `--check-only`, без обучения. Выгрузки `target/opencorpora` и `target/ud` делает `make dictionary`:

```bash
cargo run --release --locked -p rumorph-build -- target/opencorpora target/ud python/rumorph/data/ru.dict
uv run --with-editable . scripts/train_paradigms.py --dictionary python/rumorph/data/ru.dict --export target/opencorpora --output data/ru-paradigms.bin
cargo run --release --locked -p rumorph-build -- target/opencorpora target/ud python/rumorph/data/ru.dict - data/ru-paradigms.bin
uv run --with-editable . scripts/train_context.py --dictionary python/rumorph/data/ru.dict --data target/context --output data/ru-context.bin
make dictionary
```

## Проверки

Перед отправкой пул-реквеста должны проходить:

```bash
make lint        # ruff check --fix, ruff format, mypy, stubtest, cargo fmt, cargo clippy, cargo doc
make test-cov    # pytest с примерами из докстрингов (doctest) и порогом покрытия, cargo test
make docs-build  # mkdocs build --strict, если менялась документация
```

Лицензии крейтов Rust, собранных в модуль, лежат в `THIRD-PARTY-NOTICES.txt` и попадают в колеса; после изменения `Cargo.lock` файл пишется заново командой `uv run python scripts/notices.py`, иначе тест `test_third_party_notices` упадет.

То же самое выполняет CI на Python 3.11-3.15 и 3.14t, 3.15t без GIL (Linux), на Windows и macOS для одной версии Python, а также проверяет сборку на минимальной версии Rust 1.88. Повышая минимальную версию Rust, меняйте ее в `rust-version` в `Cargo.toml`, в задаче `msrv` в `ci.yml` и в документации.

## Что ожидается в пул-реквесте

- **Одна тема - один пул-реквест.** Правки не по теме лучше вынести отдельно.
- **Тесты.** Новый код покрыт тестами: код на Rust - тестами в `crates/` на маленьких словарях, собранных в самом тесте, API для Python - тестами в `tests/` на настоящем словаре, покрытие Python не ниже 90 %. Примеры из докстрингов модуля на Rust выполняются как doctest.
- **Документация.** Документация двуязычная - русская страница `docs/*.md` и английская `docs/*.en.md` рядом, тест `tests/test_docs.py` следит, чтобы у них совпадали разделы, якоря и ссылки, и выполняет примеры страниц и README: они показывают фактический вывод.
- **Совместимость.** Изменение Python API, разборов и формата словаря - только с пояснением в описании пул-реквеста: оно попадет в заметки релиза. Изменение формата словаря поднимает его версию в `crates/rumorph/src/format.rs`.
- **Стиль.** Код Python форматируется ruff, типы проверяются mypy; код Rust форматируется rustfmt и проверяется clippy без предупреждений (`make format`, `make lint`). Докстринги и комментарии - на русском, имена в коде - на английском. Комментарии в коде не дублируют то, что видно из него самого.
- **Коммиты.** Сообщения на русском в повелительном наклонении: «Добавить …», «Исправить …», «Убрать …».

Описание пул-реквеста отвечает на два вопроса: что сделано и почему. Если пул-реквест закрывает issue, укажите его номер.

## Как устроен репозиторий

- `crates/rumorph/` - ядро анализатора на Rust: формат словаря, сборка (feature `build`), разбор и команда `rumorph` (feature `cli`, `src/cli.rs`; пакет Python вызывает ее из `python/rumorph/__main__.py`); публикуется на crates.io.
- `crates/rumorph-dict-ru/` - крейт со словарем для `rumorph` (feature `bundled`): файл словаря в git не хранится, `build.rs` берет `python/rumorph/data/ru.dict` (в опубликованном крейте - `ru.dict.zst`, сжатый zstd: архив крейта на crates.io ограничен 10 МиБ), а без них собирает крейт с пустым словарем, только если задана переменная `RUMORPH_EMPTY_DICTIONARY=1` (ее задает `.cargo/config.toml` репозитория).
- `crates/rumorph-build/` - сборка словаря из выгрузки OpenCorpora, перевод тегов OpenCorpora в UD (`ud.rs`) и частоты разборов по счетчикам трибанков UD (`frequencies.rs`).
- `crates/rumorph-py/` - модуль Python `rumorph._rumorph` на PyO3.
- `python/rumorph/` - пакет Python поверх модуля; `data/ru.dict` - собранный словарь.
- `scripts/` - выгрузка словаря и корпуса OpenCorpora (`export_opencorpora.py`), снимок и перевод слов Викисловаря (`wiktionary_snapshot.py`, `wiktionary.py`), выгрузка счетчиков трибанков UD (`export_ud.py`, соглашения разметки - `conventions.py`), обучение контекстной модели и модели класса парадигмы (`train_context.py`, `train_paradigms.py`, зависимости закреплены в их lock-файлах), картинки документации по выводу моделей (`figures.py`), проверка установленного пакета перед публикацией и сравнение с другими анализаторами (`compare.py`, зависимости закреплены в `compare.py.lock`), лицензии крейтов модуля (`notices.py`).
- `data/` - веса контекстной модели (`ru-context.bin`) и модели класса парадигмы (`ru-paradigms.bin`), которые сборщик вшивает в словарь, и разборы контекстной модели для теста (`ru-context-check.tsv`).
- `tests/` - тесты пакета Python; `tests/test_docs.py` - два языка документации и ее примеры.
- `docs/` - документация MkDocs (Material), `mkdocs.yml` - навигация и перевод ее на английский.
- `.github/workflows/` - CI (`ci.yml`), публикация (`publish.yml`: словарь собирается один раз и входит в колеса для Linux, macOS и Windows и в исходники), документация (`docs.yml`: сайт публикуется по тегу релиза).

Версия пакета хранится в `pyproject.toml` и в `Cargo.toml` в записи semver (`0.1.0.dev1` - `0.1.0-dev.1`); зависимость `rumorph` от `rumorph-dict-ru` закреплена той же версией (`=0.1.0-dev.1`). Их совпадение проверяет тест. Тег версии запускает `publish.yml`: колеса и исходники собираются один раз, проверяются на всех платформах и публикуются на TestPyPI, а версия без `.devN` затем - на PyPI и крейтами на crates.io. Если публикация прервалась, перезапускайте только упавшие задания (Re-run failed jobs): пересобранные колеса отличаются побайтно, и PyPI их не примет, а задание крейтов пропускает уже опубликованный крейт. Изменения описываются в заметках GitHub Release, отдельного файла CHANGELOG нет.
