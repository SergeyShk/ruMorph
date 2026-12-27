# rumorph

Быстрый морфологический анализатор русского языка на Rust - ядро библиотеки
[ruMorph](https://github.com/SergeyShk/ruMorph) для Python.

- Разборы словоформы по словарю OpenCorpora и словам Викисловаря: лемма, часть речи и признаки
  [Universal Dependencies](https://universaldependencies.org/) по руководству UD и соглашениям SynTagRus,
  вероятность разбора.
- Незнакомые слова: числа, знаки, латиница, сокращения, слова через дефис и с приставками,
  угадывание по окончанию и модели класса парадигмы, обученной на словаре.
- Разбор предложения: контекстная модель (BiLSTM) выбирает разбор слова по соседним словам.
- Формы лексемы, форма с заданными признаками и согласование с количеством.
- Словарь отображается в память или читается из данных программы без копий: загрузка около 5 мс,
  разбор словоформы - около 0,7 мкс.

## Установка

```toml
[dependencies]
rumorph = "0.8"
```

Словарь OpenCorpora входит в крейт [`rumorph-dict-ru`](https://crates.io/crates/rumorph-dict-ru)
и подключается feature `bundled` (по умолчанию). Без нее словарь читается из файла:
`Dictionary::open`.

## Пример

```rust
use rumorph::Dictionary;

fn main() -> Result<(), rumorph::Error> {
    let dictionary = Dictionary::bundled()?;
    let analysis = &dictionary.analyze("стали")[0];
    let tag = dictionary.ud_tag(analysis.ud).unwrap();
    assert_eq!((analysis.lemma.as_str(), tag.pos()), ("стать", "VERB"));
    assert_eq!(tag.feat("Tense"), Some("Past"));

    let cat = &dictionary.analyze("кошка")[0];
    assert_eq!(dictionary.inflect(cat, &[("Case", "Gen")]).unwrap().word, "кошки");
    let ruble = &dictionary.analyze("рубль")[0];
    assert_eq!(dictionary.agree(ruble, 5).unwrap().word, "рублей");

    // Разбор с контекстом: «книги» в «Я читаю книги» - винительный падеж, без контекста - родительный
    let sentence = dictionary.analyze_sentence(&["Я", "читаю", "книги"])?;
    assert_eq!(dictionary.ud_tag(sentence[2][0].ud).unwrap().feat("Case"), Some("Acc"));

    // Свое слово изменяется по образцу словарного; копия словаря делит отображенный файл
    let coders = dictionary.clone().with_words([("вайбкодер", "геймер")])?;
    assert_eq!(coders.analyze("вайбкодерами")[0].lemma, "вайбкодер");
    Ok(())
}
```

Словарь загружается и проверяется при каждом вызове `Dictionary::bundled` и `Dictionary::open`:
создайте его один раз и разбирайте им весь текст, в том числе из нескольких потоков.

## Команда rumorph

```bash
cargo install rumorph --features cli
echo "Мы стали друзьями в ковиде." | rumorph -f conllu
```

Команда пишет леммы, части речи и признаки UD в форматах `lemmas`, `conllu`, `tsv` и `jsonl`,
а формат `text` - исходный текст с «ё» по выбранным разборам; параметры - в
[документации](https://sergeyshk.github.io/ruMorph/cli/).

## Features

- `bundled` (по умолчанию) - словарь из крейта `rumorph-dict-ru`: `Dictionary::bundled`.
- `anyseg` - разбор документа сегментатора [anySeg](https://crates.io/crates/anyseg): `Dictionary::annotate`
  записывает в столбцы LEMMA, UPOS и FEATS документа леммы, части речи и признаки UD, найденные ruMorph,
  а `Dictionary::annotate_without_context` - без контекстной модели;
  крейт anySeg - `rumorph::anyseg`.
- `build` - сборка своих словарей: `Builder`.
- `cli` - команда `rumorph`, текст на токены и предложения в ней делит anySeg.

## Лицензия

Код распространяется под лицензией MIT. Словарь в крейте `rumorph-dict-ru` собран из словаря
[OpenCorpora](https://opencorpora.org) и слов [Викисловаря](https://ru.wiktionary.org) с частотами по трибанкам
UD Taiga и GSD и контекстной моделью по ним, трибанку UD Poetry и корпусу OpenCorpora и распространяется по лицензии CC BY-SA 4.0.
