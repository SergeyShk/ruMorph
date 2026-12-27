import copy
import errno
import faulthandler
import json
import math
import os
import pickle
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import get_type_hints

import anyseg
import pytest

import rumorph
from rumorph import Analysis, Analyzer


def tag_text(analysis):
    # Строка признаков из состояния pickle - объект тега, общий для разборов одного словаря
    return analysis.__reduce__()[1][1][3]


@pytest.fixture(scope="module")
def morph():
    return Analyzer()


def test_default_dictionary(morph):
    assert morph.path == Path(rumorph.__file__).parent / "data" / "ru.dict"
    info = morph.dictionary_info
    assert info["source"] == "opencorpora.org"
    assert info["opencorpora_revision"] == "417258"
    assert info["corpus_revision"] == "4580223"
    assert info["wiktionary"]["dump"] == "2026-10-01"
    assert info["wiktionary"]["file"].endswith("ru-wiktionary-20261001.jsonl.xz")
    assert info["context"]["ud_release"] == info["frequencies"]["ud_release"] == "r2.19"
    treebanks = dict.fromkeys(["UD_Russian-GSD", "UD_Russian-Taiga"], "CC BY-SA 4.0")
    assert info["frequencies"]["treebanks"] == treebanks
    assert info["context"]["treebanks"] == treebanks | {"UD_Russian-Poetry": "CC BY-SA 4.0"}
    assert info["context"]["parts"]["UD_Russian-Poetry"] == ["train"]
    assert info["paradigms"]["opencorpora_revision"] == "417258"
    assert info["paradigms"]["wiktionary_dump"] == "2026-10-01"
    data = Path(morph.path).read_bytes()
    assert info["checksum"] == int.from_bytes(data[12:16], "little")
    assert info["word_forms"] > 3_000_000
    # Каждое обращение - новый словарь
    info["source"] = "?"
    assert morph.dictionary_info["source"] == "opencorpora.org"


def test_dictionary_info_type(morph):
    # Ключи описания словаря и вложенных описаний - из типа DictionaryInfo
    def keys(kind):
        return kind.__required_keys__ | kind.__optional_keys__

    info = morph.dictionary_info
    assert set(info) == keys(rumorph.DictionaryInfo)
    hints = get_type_hints(rumorph.DictionaryInfo)
    for name in ("wiktionary", "frequencies", "context", "paradigms"):
        assert set(info[name]) == keys(hints[name])
    assert (hints["context"], hints["paradigms"]) == (rumorph.ContextInfo, rumorph.ParadigmsInfo)
    assert set(info["context"]["corpus"]) == keys(get_type_hints(hints["context"])["corpus"])


def test_verify(morph, tmp_path):
    assert Analyzer(verify=True).analyze("стол") == morph.analyze("стол")
    # Модель, испорченная под пересчитанной суммой: загрузка ее принимает, проверка - нет
    data = bytearray(Path(morph.path).read_bytes())
    data[data.index(b"RUMCTX\0\0")] = ord("X")
    data[12:16] = zlib.crc32(data[16:]).to_bytes(4, "little")
    path = tmp_path / "damaged.dict"
    path.write_bytes(bytes(data))
    assert Analyzer(path).analyze("стол") == morph.analyze("стол")
    with pytest.raises(ValueError, match=r"damaged\.dict"):
        Analyzer(path, verify=True)
    # Отвергнутый словарь не держит файл открытым: его можно удалить и в Windows
    path.unlink()
    # Испорченная модель класса парадигмы - одна ошибка формата
    data = bytearray(Path(morph.path).read_bytes())
    data[data.index(b"RUMPAR")] = ord("X")
    data[12:16] = zlib.crc32(data[16:]).to_bytes(4, "little")
    path.write_bytes(bytes(data))
    with pytest.raises(ValueError, match="модель класса парадигмы") as error:
        Analyzer(path, verify=True)
    assert str(error.value).count("неверный формат словаря") == 1
    path.unlink()
    # Анализатор с проверкой восстанавливается из pickle тоже с проверкой
    verified = Analyzer(morph.path, verify=True)
    _, args = verified.__reduce__()
    assert args[-1] is True
    assert pickle.loads(pickle.dumps(verified)).analyze("стол") == morph.analyze("стол")


def automaton_root(data):
    # Секции словаря - длина u64 и данные до границы 8 байт; автомат словоформ - одиннадцатая,
    # адрес корня автомата fst - перед контрольной суммой в его конце
    at, sections = 16, []
    while at < len(data):
        size = int.from_bytes(data[at : at + 8], "little")
        sections.append((at + 8, size))
        at = (at + 8 + size + 7) // 8 * 8
    start, size = sections[10]
    return start + int.from_bytes(data[start + size - 12 : start + size - 4], "little")


def test_verify_is_quiet(morph, tmp_path, capfd):
    # Испорченный корень автомата роняет обход паникой: verify дает ValueError без сообщения паники
    data = Path(morph.path).read_bytes()
    root = automaton_root(data)
    for flip in (1, 2, 4, 8, 16, 32, 64, 128):
        damaged = bytearray(data)
        damaged[root] ^= flip
        damaged[12:16] = zlib.crc32(damaged[16:]).to_bytes(4, "little")
        path = tmp_path / f"root-{flip}.dict"
        path.write_bytes(bytes(damaged))
        with pytest.raises(ValueError, match="автомат словоформ поврежден"):
            Analyzer(path, verify=True)
    assert capfd.readouterr().err == ""


def test_path_argument(morph):
    assert Analyzer(str(morph.path)).path == morph.path
    assert Analyzer(path=morph.path).analyze("стали") == morph.analyze("стали")


def test_missing_dictionary(tmp_path):
    path = tmp_path / "нет.dict"
    with pytest.raises(FileNotFoundError, match="Нет файла словаря") as error:
        Analyzer(path)
    assert error.value.errno == errno.ENOENT
    assert error.value.filename == str(path)


def test_directory_instead_of_dictionary(tmp_path):
    with pytest.raises((IsADirectoryError, PermissionError)) as error:
        Analyzer(tmp_path)
    assert error.value.filename == str(tmp_path)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="именованные каналы есть только в POSIX")
def test_dictionary_from_pipe(morph, tmp_path):
    pipe = tmp_path / "ru.dict"
    os.mkfifo(pipe)
    writer = threading.Thread(target=pipe.write_bytes, args=(morph.path.read_bytes(),))
    writer.start()
    try:
        assert Analyzer(pipe).lemmatize(["стали"]) == ["стать"]
    finally:
        writer.join()


@pytest.mark.skipif(
    not Path("/dev/zero").exists(), reason="устройство /dev/zero есть только в POSIX"
)
def test_endless_device():
    with pytest.raises(ValueError, match="нет сигнатуры словаря"):
        Analyzer("/dev/zero")


@pytest.mark.parametrize("content", [b"", b"not a dictionary", b"RUMORPH\x00\x01\x00\x00\x00"])
def test_broken_dictionary(tmp_path, content):
    path = tmp_path / "broken.dict"
    path.write_bytes(content)
    with pytest.raises(ValueError, match="неверный формат словаря"):
        Analyzer(path)


def test_analyze(morph):
    analyses = morph.analyze("Стали")
    assert [analysis.lemma for analysis in analyses] == ["стать"] + ["сталь"] * 5
    assert {analysis.word for analysis in analyses} == {"стали"}
    assert {analysis.source for analysis in analyses} == {"dictionary"}
    probs = [analysis.prob for analysis in analyses]
    assert probs == sorted(probs, reverse=True)
    assert math.isclose(sum(probs), 1.0)
    assert probs[0] == pytest.approx(0.988, abs=1e-3)


@pytest.mark.parametrize("word", ["еж", "ёж", "ЕЖ", "Ёж"])
def test_yo_and_case(morph, word):
    assert {(analysis.word, analysis.lemma) for analysis in morph.analyze(word)} == {("ёж", "ёж")}


def test_e_matches_both_spellings(morph):
    assert {analysis.word for analysis in morph.analyze("все")} == {"все", "всё"}
    assert {analysis.word for analysis in morph.analyze("всё")} == {"всё"}


@pytest.mark.parametrize(
    ("word", "spelling", "lemma"),
    [("еще", "ещё", "ещё"), ("гнет", "гнёт", "гнуть"), ("замерзла", "замёрзла", "замёрзнуть")],
)
def test_frequencies_of_yo_spelling(morph, word, spelling, lemma):
    probs = [analysis.prob for analysis in morph.analyze(spelling)]
    assert [analysis.prob for analysis in morph.analyze(word)] == probs
    assert morph.lemmatize([word]) == [lemma]


def test_uniform_without_frequencies(morph):
    probs = [analysis.prob for analysis in morph.analyze("ёж")]
    assert probs == [1 / len(probs)] * len(probs)


@pytest.mark.parametrize("word", ["ежж1", "∂x", "км/ч", "100%-ный"])
def test_unknown_word(morph, word):
    # Токен, который не разобрали ни словарь, ни правила, ни угадывание, - X без признаков
    analyses = morph.analyze(word)
    assert [(a.pos, a.lemma, a.source, dict(a.feats)) for a in analyses] == [
        ("X", word.lower(), "rule", {})
    ]
    assert not morph.is_known(word)


@pytest.mark.parametrize("word", ["", " ", "Кот кот", "\x00", "\u200b\n"])
def test_not_a_token(morph, word):
    # Пустая строка, строка без видимых символов и токен с пробелом - запасной X со словом как есть
    analyses = morph.analyze(word)
    assert [(a.word, a.lemma, a.pos, a.source) for a in analyses] == [
        (word, word.lower(), "X", "rule")
    ]
    assert morph.analyze_sentence([word, "кот"])[0] == analyses


@pytest.mark.parametrize(
    ("word", "normal"),
    [
        ("мои\u0306", "мой"),
        ("е\u0308ж", "ёж"),
        ("во\u2011вторых", "во-вторых"),
        ("какой\u2010то", "какой-то"),
        ("Москва\u0301", "Москва"),
        ("за\u0300мок", "замок"),
        ("при\u00adвет", "привет"),
        ("вс\u0450", "все"),
        ("\u040dван", "Иван"),
        ("при\u2060вет", "привет"),
        ("\ufeffпривет", "привет"),
        ("cтали", "стали"),
        ("Рoccия", "Россия"),
        ("eгo", "его"),
        ("в\u2060ceх", "всех"),
        ("кот\u200b", "кот"),
        ("ко\x7fт", "кот"),
        ("\x00кот", "кот"),
        ("кот\u200d", "кот"),
        ("\u202aкот\u202c", "кот"),
        ("с\u00e1д", "сад"),
        ("Д\u00d3М", "ДОМ"),
        ("ещ\u00eb", "ещё"),
    ],
)
def test_normalized_input(morph, word, normal):
    # Разложенные «й» и «ё» (NFD), неразрывный дефис, знаки ударения (и в составленных «ѐ», «ѝ»),
    # латинские буквы-двойники (и с ударением или «ë»: «сáд», «ещë») - как обычное написание; управляющие
    # и невидимые символы убираются
    assert morph.analyze(word) == morph.analyze(normal)
    assert morph.is_known(word)


def test_mixed_scripts(morph):
    # Кириллическая «с» в английском слове - латиница, а «ТНК-BP» - две части разной письменности
    assert morph.analyze("сedar") == morph.analyze("cedar")
    assert morph.analyze("сedar")[0].pos == "X"
    assert [a.word for a in morph.analyze("ТНК-BP")] == ["ТНК-BP"]
    # Гласная с ударением в слове, которое стало латинским, остается составленной (NFC)
    assert morph.analyze("\u0422h\u00e9r\u00e8se") == morph.analyze("Th\u00e9r\u00e8se")
    assert morph.analyze("\u0422h\u00e9r\u00e8se")[0].lemma == "th\u00e9r\u00e8se"


@pytest.mark.parametrize(
    "word", ["Ma\u0308dchen", "і\u0308жак", "у\u0306", "\u0306", "cafe\u0301"]
)
def test_combining_mark_elsewhere(morph, word):
    # Знак не после «и» или «е» ничего не составляет: слово разбирается как есть
    assert morph.analyze(word)
    assert morph.lemmatize(["кот", word])[0] == "кот"


@pytest.mark.parametrize("word", ["одной", "первого", "2005-го", "г", "млн", "РСФСР"])
def test_feats_order_and_probabilities(morph, word):
    # Признаки - по алфавиту без учета регистра, как в CoNLL-U; сумма долей не больше 1
    for analysis in morph.analyze(word):
        assert list(analysis.feats) == sorted(analysis.feats, key=str.lower)
        assert 0 < analysis.prob <= 1


@pytest.mark.parametrize(
    ("word", "pos"),
    [
        ("шаров", "NOUN"),
        ("Шаров", "PROPN"),
        ("роза", "NOUN"),
        ("Роза", "PROPN"),
        ("земли", "NOUN"),
        ("Земли", "PROPN"),
        ("луной", "NOUN"),
        ("Луной", "PROPN"),
        ("Кремле", "PROPN"),
    ],
)
def test_proper_nouns_by_letter_case(morph, word, pos):
    # Строчное слово - нарицательное, с заглавной буквы чаще имя собственное
    assert morph.analyze(word)[0].pos == pos


@pytest.mark.parametrize(
    "lemma", ["вселенная", "дума", "земля", "кремль", "луна", "солнце", "христос"]
)
def test_proper_copies(morph, lemma):
    # У единственного числа этих существительных сборщик добавляет разбор PROPN (`ud::PROPER_COPIES`)
    assert any(a.pos == "PROPN" and a.lemma == lemma for a in morph.analyze(lemma.capitalize()))


@pytest.mark.parametrize(
    ("word", "lemma", "pos"),
    [
        ("зумеры", "зумер", "NOUN"),
        ("сексапила", "сексапил", "NOUN"),
        ("колициногенный", "колициногенный", "ADJ"),
        ("Дутерте", "дутерте", "PROPN"),
    ],
)
def test_wiktionary_words(morph, word, lemma, pos):
    # Слова Викисловаря, которых нет в OpenCorpora, разбираются по словарю, а не угадываются
    first = morph.analyze(word)[0]
    assert (first.lemma, first.pos, first.source) == (lemma, pos, "dictionary")
    assert morph.analyze("зумер")[0].inflect(Number="Plur", Case="Gen") == "зумеров"


def test_guess_lexeme_first(morph):
    # Первой идет угаданная лексема с наибольшей суммой долей, а не самая вероятная форма: три формы
    # лексемы «манжетик» вместе вероятнее одной формы «манжетика»
    assert morph.lemmatize(["манжетик", "сукол"]) == ["манжетик", "сукол"]
    first = morph.analyze("манжетик")[0]
    assert (first.lemma, first.source) == ("манжетик", "guess")
    # Так же через дефис, с частицей и капсом
    words = ["мини-манжетик", "манжетика-то", "АЛРОСОЙ"]
    assert morph.lemmatize(words) == ["мини-манжетик", "манжетик-то", "алроса"]
    # Формы лексем с равной суммой не перемешиваются
    lexemes = [(a.lemma, a.pos) for a in morph.analyze("Аржантана")]
    assert lexemes == sorted(lexemes, key=lexemes.index)


def test_wiktionary_after_opencorpora(morph):
    # Без долей первый разбор - лексемы OpenCorpora, а не редкого слова Викисловаря («гасило»)
    first = morph.analyze("гасил")[0]
    assert (first.lemma, first.pos) == ("гасить", "VERB")


@pytest.mark.parametrize(
    ("word", "lemma"),
    [
        ("собой", "соба"),
        ("тех", "тёха"),
        ("кроме", "кром"),
        ("катанье", "катанье"),
        ("самцов", "самцовый"),
    ],
)
def test_wiktionary_skipped(morph, word, lemma):
    # Редкое слово с формой частого, вариант лексемы OpenCorpora и краткие формы относительного прилагательного
    # из шаблона таблицы в словарь не попадают
    assert lemma not in {a.lemma for a in morph.analyze(word)}


def test_wiktionary_yo_cells(morph):
    # Ячейку, равную заголовку статьи с «ё», wiktextract не пишет: она восстанавливается
    assert morph.analyze("мудачьё")[0].inflect(Case="Acc") == "мудачьё"


def test_rare_capitalized(morph):
    # Слово с заглавной, которое словарь знает только как редкое нарицательное слово Викисловаря, - прежде всего имя
    analyses = morph.analyze("Сенна")
    assert analyses[0].pos == "PROPN"
    assert any(a.pos == "NOUN" and a.lemma == "сенна" for a in analyses)
    assert [a.pos for a in morph.analyze("сенна")] == ["NOUN"]
    assert [a.pos for a in morph.analyze("Мама")] == ["NOUN"]
    # Прилагательное с заглавной - редко имя; протяжка разбирается, как слово без нее; со своим словом
    # слово не редкое
    assert {a.pos for a in morph.analyze("Двухместный")} == {"ADJ"}
    assert morph.analyze("Се-е-енна")[0].pos == "PROPN"
    own = Analyzer(words={"сенн": "пляж"}).analyze("Сенна")
    assert {(a.lemma, a.pos) for a in own} == {("сенна", "NOUN"), ("сенн", "NOUN")}


def test_is_known(morph):
    assert morph.is_known("Ежи")
    assert morph.is_known("СТАЛИ")


def test_analyze_many(morph):
    words = ["мама", "мыла", "раму", "вайбкодер", "Ёж"]
    assert morph.analyze_many(words) == [morph.analyze(word) for word in words]
    assert morph.analyze_many(word for word in words) == morph.analyze_many(tuple(words))
    assert morph.analyze_many([]) == []


def test_analyze_sentence(morph):
    words = ["Я", "читаю", "книги", ",", "а", "он", "видит", "меня"]
    sentence = morph.analyze_sentence(words)

    def key(analysis):
        return analysis.word, analysis.lemma, analysis.pos, tuple(analysis.feats.items())

    # Те же разборы, что без контекста, в другом порядке и с вероятностями в контексте
    for analyses, word in zip(sentence, words, strict=True):
        assert sorted(map(key, analyses)) == sorted(map(key, morph.analyze(word)))
        assert math.isclose(sum(analysis.prob for analysis in analyses), 1.0)
    assert morph.analyze("книги")[0].feats["Case"] == "Gen"
    assert sentence[2][0].feats["Case"] == "Acc"
    steel = morph.analyze_sentence(["Мост", "сделан", "из", "стали"])[3][0]
    assert (steel.lemma, steel.pos) == ("сталь", "NOUN")
    assert morph.analyze_sentence(word for word in words) == sentence
    assert morph.analyze_sentence([]) == []
    # Свои слова и pickle анализатора
    own = Analyzer(words={"вайбкодер": "геймер"})
    assert own.analyze_sentence(["Вижу", "вайбкодера"])[1][0].lemma == "вайбкодер"
    restored = pickle.loads(pickle.dumps(morph))
    assert restored.analyze_sentence(words) == sentence


def test_model_as_trained(morph):
    # Предложения проверочных частей Taiga и GSD с вероятностями квантованной модели из обучения:
    # анализатор считает признаки и слои модели так же
    sentences = {}
    path = Path(__file__).parents[1] / "data" / "ru-context-check.tsv"
    for line in path.read_text(encoding="utf-8").splitlines():
        sentence, token, form, *key, prob = line.split("\t")
        tokens = sentences.setdefault(sentence, {})
        tokens.setdefault(token, (form, []))[1].append((key, float(prob)))
    assert len(sentences) >= 20
    for tokens in sentences.values():
        analyses = morph.analyze_sentence([form for form, _ in tokens.values()])
        for (form, expected), found in zip(tokens.values(), analyses, strict=True):
            given = [([a.pos, tag_text(a) or "_", a.source], a.prob) for a in found]
            for (key, prob), (wanted, trained) in zip(
                sorted(given), sorted(expected), strict=True
            ):
                assert key == wanted, form
                assert math.isclose(prob, trained, abs_tol=1e-4), form


def test_analyze_sentence_input(morph):
    def first(sentence):
        return [(a[0].lemma, a[0].pos, a[0].feats, a[0].prob) for a in sentence]

    # Модель видит слово, как analyze: без ударений, мягких переносов и латинских двойников
    plain = morph.analyze_sentence(["Мост", "сделан", "из", "стали"])
    marked = morph.analyze_sentence(["Мо\u0301ст", "сде\u00adлан", "из", "cтали"])
    assert first(marked) == first(plain)
    # Токен без видимых символов (метка направления текста) модель не видит: он X, соседи - как без него
    marks = morph.analyze_sentence(["Мост", "сделан", "из", "\u200e", "стали", "\u2066"])
    assert first(marks[:3] + marks[4:5]) == first(plain)
    assert [a[0].pos for a in (marks[3], marks[5])] == ["X", "X"]
    # Длинное предложение - частями по 256 слов
    words = ["Мы", "стали", "друзьями"] * 100
    chunks = morph.analyze_sentence(words[:256]) + morph.analyze_sentence(words[256:])
    assert first(morph.analyze_sentence(words)) == first(chunks)


def test_analyze_sentence_line_starts(morph):
    def first(sentence):
        return [(a[0].lemma, a[0].pos, a[0].feats, a[0].prob) for a in sentence]

    # Заглавная в начале строки стиха - как в начале предложения, а не признак имени
    words = [
        "В",
        "широкошумном",
        "качается",
        "море",
        "Снова",
        "со",
        "мной",
        "корабля",
        "колыбель",
        ".",
    ]
    assert morph.analyze_sentence(words)[4][0].pos == "PROPN"
    lines = morph.analyze_sentence(words, line_starts=[4])
    assert (lines[4][0].lemma, lines[4][0].pos) == ("снова", "ADV")
    assert morph.analyze_sentence(words, line_starts=(i for i in [4])) == lines
    for empty in (None, []):
        assert first(morph.analyze_sentence(words, line_starts=empty)) == first(
            morph.analyze_sentence(words)
        )
    # Номера - в целом предложении, и во втором куске из 256 слов тоже
    long = ["Мы", "стали", "друзьями"] * 99 + words
    tail = morph.analyze_sentence(long, line_starts=[297 + 4])[256:]
    assert first(tail) == first(morph.analyze_sentence(long[256:], line_starts=[41 + 4]))
    with pytest.raises(TypeError, match="line_starts должен быть набором"):
        morph.analyze_sentence(words, line_starts=4)
    with pytest.raises(TypeError, match="должен быть целым"):
        morph.analyze_sentence(words, line_starts=["4"])
    for wrong in (len(words), -1):
        with pytest.raises(ValueError, match="вне предложения"):
            morph.analyze_sentence(words, line_starts=[wrong])


def test_surname_candidates(morph):
    # Слово с заглавной без имени собственного в словаре - еще и фамилия, первым - словарный разбор
    analyses = morph.analyze("Рогожин")
    assert (analyses[0].lemma, analyses[0].pos) == ("рогожина", "NOUN")
    surname = [a for a in analyses if a.pos == "PROPN"]
    assert [(a.lemma, a.feats.get("NameType"), a.source) for a in surname] == [
        ("рогожин", "Sur", "guess")
    ]
    assert sum(a.prob for a in surname) == pytest.approx(0.2)
    assert morph.analyze_sentence(["Он", "увидел", "Рогожина"])[2][0].pos == "PROPN"
    # Строчное слово и слово с именем собственным в словаре не меняются
    assert all(a.pos != "PROPN" for a in morph.analyze("рогожин"))
    assert all(a.source == "dictionary" for a in morph.analyze("Иванов"))
    # Фамилия - не первым разбором, и когда словарные разборы делят долю поровну
    assert morph.lemmatize(["Рядовым", "Старшины"]) == ["рядовой", "старшина"]
    assert any(a.pos == "PROPN" for a in morph.analyze("Рядовым"))


def test_particle_word_with_yo(morph):
    # Первая часть слова с частицей - в написании словаря: по ней строятся формы
    analysis = morph.analyze("белье-то")[0]
    assert (analysis.word, analysis.lemma) == ("бельё-то", "бельё-то")
    assert analysis.inflect(Case="Gen") == "белья-то"
    assert len(analysis.forms()) == 6
    assert morph.analyze("Белье-то")[0].word == "Бельё-то"


def test_analyze_sentence_errors(morph, tmp_path):
    with pytest.raises(TypeError, match="набор слов"):
        morph.analyze_sentence("стол")
    with pytest.raises(TypeError):
        morph.analyze_sentence(["стол", 1])
    # Словарь формата 6 - без секции контекстной модели: разбор слов работает, предложения - нет
    data = bytearray(Path(morph.path).read_bytes())
    at = 16
    for _ in range(16):
        length = int.from_bytes(data[at : at + 8], "little")
        at += 8 + (length + 7) // 8 * 8
    old = data[:at]
    old[8:12] = (6).to_bytes(4, "little")
    old[12:16] = zlib.crc32(old[16:]).to_bytes(4, "little")
    path = tmp_path / "old.dict"
    path.write_bytes(bytes(old))
    analyzer = Analyzer(path)
    assert analyzer.analyze("стол") == morph.analyze("стол")
    for words in (["стол"], []):
        with pytest.raises(ValueError, match="нет контекстной модели"):
            analyzer.analyze_sentence(words)
    for text in ("Стол.", ""):
        with pytest.raises(ValueError, match="нет контекстной модели"):
            analyzer.annotate(anyseg.Segmenter("ru").segment(text))
    # Без контекста модель не нужна
    document = anyseg.Segmenter("ru").segment("Стол.")
    analyzer.annotate(document, context=False)
    assert document.column("lemma") == ["стол", "."]


class Document:
    """Документ с интерфейсом anyseg.Document: формы, предложения из номеров слов, столбцы"""

    def __init__(self, forms, sentences):
        self.forms, self.columns = forms, {}
        self.sentences = [
            SimpleNamespace(words=[SimpleNamespace(index=index) for index in sentence])
            for sentence in sentences
        ]

    def column(self, name):
        return self.forms if name == "form" else self.columns[name]

    def set_columns(self, **columns):
        self.columns.update(columns)


def test_annotate(morph):
    document = anyseg.Segmenter("ru").segment("Мост сделан из стали.\n\nМы стали друзьями.")
    assert morph.annotate(document) is document
    assert [word.lemma for word in document.sentences[0].words] == [
        "мост",
        "сделать",
        "из",
        "сталь",
        ".",
    ]
    # Столбцы - первый разбор analyze_sentence каждого предложения
    expected = []
    for sentence in document.sentences:
        forms = [word.form for word in sentence.words]
        for analyses in morph.analyze_sentence(forms):
            first = analyses[0]
            feats = "|".join(f"{name}={value}" for name, value in first.feats.items()) or None
            expected.append((first.lemma, first.pos, feats))
    names = ("lemma", "upos", "feats")
    assert list(zip(*(document.column(name) for name in names), strict=True)) == expected
    assert "4\tстали\tсталь\tNOUN" in document.to_conllu()
    # Документ - любой объект с тем же интерфейсом; разбор заменяет прежние столбцы
    own = Document(["Мы", "стали", "друзьями", "\u200b"], [[0, 1, 2], [3], []])
    own.columns["lemma"] = ["?"] * 4
    assert morph.annotate(own) is own
    assert own.columns == {
        "lemma": ["мы", "стать", "друг", "\u200b"],
        "upos": ["PRON", "VERB", "NOUN", "X"],
        "feats": [
            "Case=Nom|Number=Plur|Person=1|PronType=Prs",
            "Aspect=Perf|Mood=Ind|Number=Plur|Tense=Past|VerbForm=Fin|Voice=Act",
            "Animacy=Anim|Case=Ins|Gender=Masc|Number=Plur",
            None,
        ],
    }
    # Без контекста - первый разбор analyze каждого слова
    morph.annotate(document, context=False)
    assert document.column("lemma") == [
        morph.analyze(word)[0].lemma for word in document.column("form")
    ]
    # Предложения идут подряд и покрывают все слова документа
    for forms, sentences in (
        (["Мы"], [[0, 1]]),
        (["Мы", "стали", "друзьями"], [[1, 2], [0]]),
        (["Мы", "стали"], [[0]]),
        (["Мы", "стали", "друзьями"], [[0, 2]]),
        (["Мы"], [[-1]]),
    ):
        with pytest.raises(ValueError, match="не идут подряд по всем его словам"):
            morph.annotate(Document(forms, sentences))
    # Формы - строки, слова предложения - набор, номера слов - целые числа; суррогат - U+FFFD
    for forms, sentences, message in (
        (["Мы", None], [[0, 1]], "Каждое слово должно быть строкой"),
        ("Мы", [[0]], "Ожидается набор слов"),
        (["Мы"], [["0"]], "слова типа SimpleNamespace должен быть целым числом, а не str"),
    ):
        with pytest.raises(TypeError, match=message):
            morph.annotate(Document(forms, sentences))
    surrogate = Document(["\ud800"], [[0]])
    morph.annotate(surrogate)
    assert surrogate.columns["lemma"] == ["\ufffd"]


def test_annotate_not_a_document(morph):
    protocol = (
        "Документ должен быть anyseg.Document или объектом с column, sentences и set_columns"
    )
    with pytest.raises(TypeError, match=f"^{protocol}, а не str$") as error:
        morph.annotate("Мы стали друзьями.")
    assert isinstance(error.value.__cause__, AttributeError)
    document = Document(["Мы"], [[0]])
    for sentences, message in (
        ([["Мы"]], "Предложение документа должно быть объектом с words, а не list"),
        (
            [SimpleNamespace(words=["Мы"])],
            "Номер index слова типа str должен быть целым числом, а не builtin_function_or_method",
        ),
        (
            [SimpleNamespace(words=[0])],
            "Слово документа должно быть объектом с номером index, а не int",
        ),
    ):
        document.sentences = sentences
        with pytest.raises(TypeError, match=f"^{message}$"):
            morph.annotate(document)
    assert document.columns == {}


def test_lemmatize(morph):
    words = ["Мы", "стали", "друзьями", "в", "ДРИПЕ", "ковиде"]
    assert morph.lemmatize(words) == ["мы", "стать", "друг", "в", "дрипе", "ковид"]
    assert morph.lemmatize(iter(words)) == morph.lemmatize(words)


@pytest.mark.parametrize("method", ["analyze_many", "lemmatize"])
def test_words_must_be_strings(morph, method):
    with pytest.raises(TypeError, match="не строка"):
        getattr(morph, method)("стали")
    with pytest.raises(TypeError, match="элемент 1 - int"):
        getattr(morph, method)(["стали", 5])
    with pytest.raises(TypeError, match="элемент 0 - bytes"):
        getattr(morph, method)([b"stali"])


def test_threads(morph):
    chunks = [["мама", "мыла", "раму"] * 1000, ["стали", "все", "ёж"] * 1000] * 4
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(morph.lemmatize, chunks))
    assert results == [morph.lemmatize(chunk) for chunk in chunks]


def test_analyses_of_threads(morph, tmp_path):
    # Разборы держат анализатор через ручку своего потока: в других потоках они работают,
    # а анализатор освобождается вместе с последним разбором
    path = tmp_path / "ru.dict"
    shutil.copy(morph.path, path)
    analyzer = Analyzer(path)
    references = sys.getrefcount(analyzer)
    with ThreadPoolExecutor(max_workers=4) as pool:
        analyses = list(pool.map(analyzer.analyze, ["стали", "ежа", "мама", "кошки"] * 4))
        forms = list(pool.map(lambda found: [form.word for form in found[0].forms()], analyses))
        restored = list(pool.map(lambda found: pickle.loads(pickle.dumps(found)), analyses))
    assert analyses == [analyzer.analyze(word) for word in ["стали", "ежа", "мама", "кошки"] * 4]
    assert forms == [[form.word for form in found[0].forms()] for found in analyses]
    assert restored == analyses
    assert analyses[0][0].inflect(Number="Sing", Gender="Fem") == "стала"
    assert sys.getrefcount(analyzer) > references
    del analyses, restored
    assert sys.getrefcount(analyzer) == references


def test_last_dictionary_stays_loaded(morph, tmp_path):
    # Последний словарь процесс держит и без анализаторов: объекты его тегов - те же
    path = tmp_path / "ru.dict"
    shutil.copy(morph.path, path)
    text = tag_text(Analyzer(path).analyze("стали")[0])
    assert tag_text(Analyzer(path).analyze("стали")[0]) is text


def test_more_analyzers_than_handle_slots(morph):
    # Анализаторов больше, чем ручек помнит поток: вытесненные ручки живут в своих разборах
    analyzers = [Analyzer(morph.path) for _ in range(10)]
    analyses = [analyzer.analyze("ежа")[0] for analyzer in analyzers * 2]
    expected = [form.word for form in morph.analyze("ежа")[0].forms()]
    assert all([form.word for form in analysis.forms()] == expected for analysis in analyses)
    restored = [pickle.loads(pickle.dumps(analysis)) for analysis in analyses]
    assert restored == analyses
    assert {analysis.forms()[1].word for analysis in restored} == {"ежа"}


def test_analysis(morph):
    first, second = morph.analyze("ёж")[:2]
    assert first == morph.analyze("еж")[0]
    assert first != second
    assert first != "ёж"
    assert hash(first) == hash(morph.analyze("еж")[0])
    assert len(set(morph.analyze("стали"))) == 6
    assert repr(first) == (
        "Analysis(word='ёж', lemma='ёж', pos='NOUN', "
        "feats={'Animacy': 'Anim', 'Case': 'Nom', 'Gender': 'Masc', 'Number': 'Sing'}, labels='', "
        f"prob={first.prob!r}, source='dictionary')"
    )
    assert repr(morph.analyze("мама")[0]).endswith("prob=1.0, source='dictionary')")
    assert repr(morph) == f"Analyzer(path={str(morph.path)!r})"
    with pytest.raises(AttributeError):
        first.lemma = "еж"
    with pytest.raises(TypeError):
        Analysis()


def test_ud_fields(morph):
    analysis = morph.analyze("стали")[0]
    assert analysis.pos == "VERB"
    assert analysis.feats == {
        "Aspect": "Perf",
        "Mood": "Ind",
        "Number": "Plur",
        "Tense": "Past",
        "VerbForm": "Fin",
        "Voice": "Act",
    }
    assert analysis.labels == frozenset({"intr"})
    assert list(analysis.feats) == sorted(analysis.feats)
    feats = analysis.feats
    feats["Tense"] = "Pres"
    assert analysis.feats["Tense"] == "Past"
    assert json.loads(json.dumps(analysis.feats)) == analysis.feats
    assert copy.deepcopy(analysis) == analysis
    assert pickle.loads(pickle.dumps(analysis.feats)) == analysis.feats


@pytest.mark.parametrize(
    ("word", "lemma", "pos", "feats"),
    [
        ("который", "который", "DET", {"Case": "Nom"}),
        ("бы", "бы", "AUX", {"Mood": "Cnd"}),
        ("будет", "быть", "AUX", {"Tense": "Fut"}),
        ("стали", "стать", "VERB", {"Voice": "Act"}),
        ("используется", "использовать", "VERB", {"Voice": "Pass"}),
        ("используется", "использоваться", "VERB", {"Voice": "Mid"}),
        ("всё", "всё", "PART", {}),
        ("тоже", "тоже", "PART", {}),
        ("во", "в", "ADP", {}),
        ("однако", "однако", "ADV", {"Degree": "Pos"}),
        ("можно", "можно", "VERB", {}),
        ("кто", "кто", "PRON", {"Animacy": "Anim"}),
        ("это", "это", "PRON", {"Animacy": "Inan", "Case": "Nom"}),
        ("Ивановой", "иванова", "PROPN", {"NameType": "Sur", "Gender": "Fem"}),
        ("важнейшей", "важнейший", "ADJ", {"Degree": "Sup"}),
        ("об", "об", "ADP", {}),
        ("денег", "деньги", "NOUN", {"Number": "Plur"}),
        ("РФ", "рф", "PROPN", {"Abbr": "Yes", "NameType": "Geo"}),
        ("там", "там", "ADV", {"PronType": "Dem"}),
        ("никогда", "никогда", "ADV", {"PronType": "Neg"}),
        ("таков", "таков", "DET", {"PronType": "Dem", "Variant": "Short"}),
        ("когда-либо", "когда-либо", "ADV", {"PronType": "Ind"}),
        ("себя", "себя", "PRON", {"PronType": "Prs", "Reflex": "Yes"}),
        ("два", "два", "NUM", {"NumForm": "Word", "NumType": "Card"}),
        ("90-х", "90-й", "ADJ", {"NumForm": "Combi", "NumType": "Ord"}),
        ("кино", "кино", "NOUN", {"InflClass": "Ind"}),
        ("кстати", "кстати", "ADV", {"Degree": "Pos"}),
        ("в-четвёртых", "в-четвёртых", "ADV", {"Degree": "Pos"}),
        ("скажем", "сказать", "VERB", {}),
        ("значит", "значит", "ADV", {}),
        ("нужно", "нужный", "ADJ", {"Variant": "Short", "Gender": "Neut"}),
        ("несколько", "несколько", "NUM", {"Case": "Acc", "Animacy": "Inan"}),
        ("что-то", "что-то", "PRON", {"Case": "Nom", "PronType": "Ind"}),
        ("вуз", "вуз", "NOUN", {"Case": "Nom", "Number": "Sing"}),
        ("нечем", "нечего", "VERB", {"Case": "Ins", "Polarity": "Neg"}),
        ("никто", "никто", "PRON", {"Gender": "Masc", "PronType": "Neg"}),
        ("многие", "многие", "PRON", {"Animacy": "Anim"}),
        ("нельзя", "нельзя", "VERB", {"Polarity": "Neg"}),
        ("использовать", "использовать", "VERB", {"Aspect": "Imp"}),
        ("счастье", "счастье", "NOUN", {"Case": "Nom"}),
        ("б", "бы", "AUX", {"Mood": "Cnd"}),
        ("ж", "же", "PART", {}),
        ("чтоб", "чтобы", "SCONJ", {"Mood": "Cnd"}),
        ("дальнейший", "дальнейший", "ADJ", {"Degree": "Sup"}),
        ("наилучший", "наилучший", "ADJ", {"Degree": "Pos"}),
    ],
)
def test_syntagrus_conventions(morph, word, lemma, pos, feats):
    # Перевод в соглашения SynTagRus: такой разбор есть, а его место задают частоты
    analysis = next(a for a in morph.analyze(word) if (a.lemma, a.pos) == (lemma, pos))
    assert feats.items() <= analysis.feats.items()


def test_possessive_determiners(morph):
    # «его», «её», «их» в SynTagRus - Poss=Yes|PronType=Prs без падежа: один разбор DET
    for word in ["его", "её", "их"]:
        determiners = [a for a in morph.analyze(word) if a.pos == "DET"]
        assert len(determiners) == 1, word
        assert dict(determiners[0].feats) == {"Poss": "Yes", "PronType": "Prs"}


@pytest.mark.parametrize(
    ("word", "lemma", "feats"),
    [
        ("того", "то", {"Case": "Gen", "Gender": "Neut", "PronType": "Dem"}),
        ("всего", "всё", {"Case": "Gen", "Animacy": "Inan", "PronType": "Tot"}),
        ("всех", "все", {"Case": "Acc", "Animacy": "Anim", "Number": "Plur"}),
    ],
)
def test_substantive_pronouns(morph, word, lemma, feats):
    pronouns = [a for a in morph.analyze(word) if a.pos == "PRON" and a.lemma == lemma]
    assert any(feats.items() <= a.feats.items() for a in pronouns), word
    assert all(form.lemma == lemma for form in pronouns[0].forms())


def test_comparative_degree(morph):
    assert {a.pos: a.feats["Degree"] for a in morph.analyze("больше")} == {
        "ADJ": "Cmp",
        "ADV": "Cmp",
    }
    # «выше» в лексеме наречия «высоко» - наречие, а не прилагательное
    assert all(a.pos != "ADJ" for a in morph.analyze("выше"))
    # Сравнительная степень прилагательного - и наречия с леммой положительной степени
    adverb = next(a for a in morph.analyze("раньше") if a.pos == "ADV")
    assert (adverb.lemma, adverb.feats["Degree"]) == ("рано", "Cmp")
    assert [form.word for form in adverb.forms()] == ["рано", "раньше", "пораньше"]
    assert adverb.inflect(Degree="Pos") == "рано"
    assert [form.word for form in morph.analyze("рано")[0].forms()] == ["рано"]
    lesser = next(a for a in morph.analyze("меньше") if a.pos == "ADV")
    assert (lesser.lemma, lesser.feats["PronType"]) == ("мало", "Tot")
    assert all(a.pos != "ADV" for a in morph.analyze("меньшее"))


@pytest.mark.parametrize(
    ("word", "lemma", "pos", "feats"),
    [
        ("есть", "быть", "VERB", {"Tense": "Pres"}),
        ("бы", "бы", "PART", {}),
        ("это", "это", "PART", {}),
        ("одной", "один", "DET", {"Case": "Gen", "PronType": "Ind"}),
        ("другу", "друг", "PRON", {"Case": "Dat", "PronType": "Rcp"}),
        ("двум", "два", "NUM", {"Case": "Dat", "Gender": "Fem"}),
        ("хочется", "хотеться", "VERB", {"Person": "3"}),
    ],
)
def test_context_analyses(morph, word, lemma, pos, feats):
    """Разборы, которые различает только контекст, есть среди разборов словоформы"""
    analyses = [a for a in morph.analyze(word) if (a.lemma, a.pos) == (lemma, pos)]
    assert any(feats.items() <= a.feats.items() for a in analyses), word
    assert all(form.lemma == lemma for form in analyses[0].forms())


def test_adjective_proper_names_are_labels(morph):
    analysis = morph.analyze("украинского")[0]
    assert "NameType" not in analysis.feats
    assert "Geox" in analysis.labels


def test_abbreviated_word_without_case(morph):
    # Сокращение «им.» - форма лексемы «имя»: без падежа, как в SynTagRus
    assert dict(morph.analyze("им.")[0].feats) == {"Abbr": "Yes"}


def test_female_surname_plural_forms(morph):
    female = next(a for a in morph.analyze("Иванова") if a.feats.get("Gender") == "Fem")
    words = [form.word for form in female.forms()]
    assert {"иванова", "ивановой", "ивановы", "ивановых"} <= set(words)
    # Копии форм множественного числа не меняют разбор «Ивановых»
    assert {a.lemma for a in morph.analyze("Ивановых") if a.pos == "PROPN"} == {"иванов"}


def test_female_surname_plural_pickles(morph):
    # Копии форм множественного числа в женской лексеме восстанавливаются из pickle
    female = next(a for a in morph.analyze("Иванова") if a.feats.get("Gender") == "Fem")
    plural = [form for form in female.forms() if form.feats.get("Number") == "Plur"]
    assert plural
    assert all(pickle.loads(pickle.dumps(form)) == form for form in plural)


def test_lemma_order_kept(morph):
    # Несовершенный вид раньше совершенного только внутри глагола: другие леммы не сдвигаются
    assert morph.lemmatize(["ум", "провожу", "заводил", "нагоняем"]) == [
        "ум",
        "проводить",
        "заводить",
        "нагонять",
    ]


def test_declinable_abbreviation_label(morph):
    analysis = morph.analyze("вузов")[0]
    assert "Abbr" not in analysis.feats
    assert "Abbr" in analysis.labels
    assert morph.analyze("РФ")[0].feats["Abbr"] == "Yes"


def test_yo_spellings_merged(morph):
    adjectives = [a for a in morph.analyze("недалеко") if a.pos == "ADJ"]
    assert [a.word for a in adjectives] == ["недалеко"]


def test_spelling_without_frequencies(morph):
    # Частоты есть только у «совершённого»: разборы «совершенного» получают среднюю долю
    analyses = morph.analyze("совершенного")
    assert all(a.prob > 0 for a in analyses)
    assert math.isclose(sum(a.prob for a in analyses), 1.0)


def test_clusivity_label(morph):
    assert "incl" in morph.analyze("пойдёмте")[0].labels
    assert "excl" in morph.analyze("иди")[0].labels


@pytest.mark.parametrize(
    ("word", "parenthetical"),
    [
        ("кстати", True),
        ("наверно", True),
        ("видимо", True),
        ("правда", True),
        ("значит", True),
        # Сравнительная степень, которая обычно вводная
        ("вернее", True),
        ("точнее", True),
        ("короче", True),
        ("вообще", False),
        ("случайно", False),
        ("кажется", False),
    ],
)
def test_parenthetical_label(morph, word, parenthetical):
    # Prnt - у наречия, которое обычно вводное; глагол и обычное наречие его не получают
    labels = {label for a in morph.analyze(word) if a.pos == "ADV" for label in a.labels}
    assert ("Prnt" in labels) == parenthetical


@pytest.mark.parametrize(
    ("words", "at", "parenthetical"),
    [
        (["промолвил", "он", "наконец", "."], 2, False),
        (["Наконец", ",", "мы", "приехали"], 0, True),
        (["Однако", "мы", "не", "стали"], 0, False),
        (["Однако", ",", "это", "так"], 0, True),
        (["Он", "—", "правда", "—", "пришел"], 2, True),
        # Дефис частицы («наконец-то» - три токена) не обособляет
        (["Он", "наконец", "-", "то", "пришел", "."], 1, False),
        # Тире реплики в начале предложения не обособляет
        (["—", "Однако", "мы", "не", "стали", "."], 1, False),
        # Токен без видимых символов между словом и запятой не считается, слово - как у analyze
        (["Наконец", "\u200e", ",", "мы", "пришли"], 0, True),
        (["Одна\u0301ко", "мы", "не", "стали"], 0, False),
        # Слово, которое почти всегда вводное, сохраняет помету и без запятых
        (["например", "кот"], 0, True),
    ],
)
def test_parenthetical_by_commas(morph, words, at, parenthetical):
    # У слов, которые часто не вводные, в предложении Prnt - только рядом с запятой или тире
    assert ("Prnt" in morph.analyze_sentence(words)[at][0].labels) == parenthetical
    # Без предложения - как в словаре
    assert "Prnt" in morph.analyze(words[at])[0].labels


def test_parenthetical_by_commas_pickle(morph):
    # Разбор, у которого правило сняло помету, после pickle сохраняет формы лексемы
    analysis = morph.analyze_sentence(["он", "вернее", "пришел"])[1][0]
    restored = pickle.loads(pickle.dumps(analysis))
    assert restored == analysis
    assert "Prnt" not in restored.labels
    assert restored.inflect(Degree="Pos") == "верно"


def test_parenthetical_adverb_keeps_lexeme(morph):
    # Вводное наречие остается своей лексемой: сравнительная степень и помета Prdx на месте
    assert ("вероятно", "Cmp") in {
        (a.lemma, a.feats.get("Degree")) for a in morph.analyze("вероятнее")
    }
    adverb = next(a for a in morph.analyze("бесспорно") if a.pos == "ADV")
    assert {"Prdx", "Prnt"} <= adverb.labels


def test_merged_analyses(morph):
    analyses = morph.analyze("так")
    keys = [(a.word, a.lemma, a.pos, dict(a.feats)) for a in analyses]
    assert len(keys) == len({repr(key) for key in keys})
    assert analyses[0].pos == "ADV"
    assert math.isclose(sum(a.prob for a in analyses), 1.0)


def test_own_words():
    morph = Analyzer(words={"вайбкодер": "геймер", "зечь": ("печь", "VERB"), "тов": "проф"})
    analysis = morph.analyze("Вайбкодерами")[0]
    assert (analysis.lemma, analysis.pos, analysis.source) == ("вайбкодер", "NOUN", "dictionary")
    assert analysis.inflect(Case="Gen", Number="Sing") == "вайбкодера"
    assert [form.word for form in analysis.forms()][:3] == [
        "вайбкодер",
        "вайбкодера",
        "вайбкодеру",
    ]
    assert morph.is_known("вайбкодеры")
    assert not Analyzer().is_known("вайбкодеры")
    assert {a.pos for a in morph.analyze("зечет")} == {"VERB"}
    assert morph.lemmatize(["тов."]) == ["товарищ"]
    # Анализатор без своих слов их не знает, а pickle сохраняет их
    assert Analyzer().analyze("вайбкодерами")[0].source == "guess"
    restored, copied = pickle.loads(pickle.dumps([morph, analysis]))
    assert copied == analysis
    assert restored.analyze("вайбкодеру")[0].lemma == "вайбкодер"
    assert Analyzer(words={}).analyze("вайбкодерами")[0].source == "guess"
    # Свои слова - только именованным аргументом
    with pytest.raises(TypeError, match="positional"):
        Analyzer(None, {"вайбкодер": "геймер"})
    # Образец-наречие дает одну форму: сравнительная степень другого корня не переносится
    adverb = Analyzer(words={"вайбово": "рано"}).analyze("вайбово")[0]
    assert (adverb.pos, [form.word for form in adverb.forms()]) == ("ADV", ["вайбово"])


def test_own_words_sample_pair():
    # Пара - кортеж или список, как из JSON; пустая часть речи - как без нее
    words = json.loads('{"зечь": ["печь", "VERB"], "вайбкодер": ["геймер", ""]}')
    morph = Analyzer(words=words)
    assert {a.pos for a in morph.analyze("зечет")} == {"VERB"}
    assert morph.analyze("вайбкодерами")[0].source == "dictionary"
    assert pickle.loads(pickle.dumps(morph)).analyze("зечет") == morph.analyze("зечет")
    with pytest.raises(ValueError, match="У образца «печь» лексемы разных частей речи"):
        Analyzer(words={"зечь": ("печь", "")})
    expected = "^Образец должен быть строкой или парой строк «образец, часть речи», а "
    for pair, reason in (
        (["геймер"], "не list из 1 элементов"),
        (("геймер", "NOUN", ""), "не tuple из 3 элементов"),
        (["геймер", None], "элемент 1 - NoneType"),
        ({"геймер", "NOUN"}, "не set"),
    ):
        with pytest.raises(TypeError, match=f"{expected}{reason}$"):
            Analyzer(words={"вайбкодер": pair})


@pytest.mark.parametrize(
    ("word", "sample", "query"),
    [
        ("вайбко\u0301дер", "геймер", "вайбкодерами"),
        ("зе\u0308мер", "геймер", "зёмерами"),
        ("вайб\u00adкодер", "геймер", "вайбкодерами"),
        ("вайбкодeр", "геймер", "вайбкодерами"),
        ("вайбкодер", "ге\u0301ймер", "вайбкодерами"),
    ],
)
def test_own_words_in_query_spelling(word, sample, query):
    # Ударение, разложенная «ё», мягкий перенос и латинские двойники приводятся, как в запросе
    morph = Analyzer(words={word: sample})
    assert morph.analyze(query)[0].source == "dictionary"
    assert morph.is_known(query)


def test_own_words_like_dictionary_words():
    # Копии форм фамилий не дают лишних разборов, а словарное слово - сдвига долей
    morph = Analyzer()
    surname = Analyzer(words={"петренков": ("иванов", "PROPN")})
    for own, known in [("петренковы", "ивановы"), ("петренковых", "ивановых")]:
        proper = [a.feats for a in morph.analyze(known) if a.pos == "PROPN"]
        assert [a.feats for a in surname.analyze(own)] == proper
    steel = Analyzer(words={"сталь": "сталь"})
    assert steel.analyze("стали") == morph.analyze("стали")


@pytest.mark.parametrize(
    ("words", "error", "message"),
    [
        ({"зечь": "печь"}, ValueError, "У образца «печь» лексемы разных частей речи (NOUN, VERB)"),
        (
            {"зечь": ("печь", "ADJ")},
            ValueError,
            "У образца «печь» нет лексем ADJ, есть NOUN, VERB",
        ),
        ({"бот": "вайбкодер"}, ValueError, "Образца «вайбкодер» нет в словаре"),
        ({"": "кот"}, ValueError, "Свое слово пустое"),
        (
            {"вайбкодер ": "геймер"},
            ValueError,
            "Свое слово «вайбкодер » с пробелом не найдется в тексте",
        ),
        ({"а": "мама"}, ValueError, "«а» не изменяется по образцу «мама»"),
        ({"кошка": "мышь"}, ValueError, "«кошка» не изменяется по образцу «мышь»"),
        ("вайбкодер", TypeError, "Свои слова должны быть словарем «слово: образец», а не str"),
        ({"вайбкодер": 1}, TypeError, "Образец должен быть строкой или парой строк"),
        ({1: "кот"}, TypeError, "Свое слово должно быть строкой, а не int"),
        (
            type("Items", (), {"items": lambda self: [1]})(),
            TypeError,
            "Элемент items() своих слов должен быть парой «слово, образец», а не int",
        ),
        (
            type("Items", (), {"items": lambda self: [("а", "б", "в")]})(),
            TypeError,
            "Элемент items() своих слов должен быть парой «слово, образец», а не кортежем из 3 элементов",
        ),
    ],
)
def test_own_words_errors(words, error, message):
    with pytest.raises(error, match=re.escape(message)):
        Analyzer(words=words)


def test_own_words_with_separators():
    # Табуляция и перевод строки не прячутся за копию с похожей записью
    morph = Analyzer(words={"вайбкодер": "геймер"})
    for words in [
        {"вайбкодер": "геймер\t"},
        {"вайбкодер": "геймер\t\nбумер\tвайбкодер"},
        {"кот\tстол": "NOUN"},
        {"вайбкодер": ("печь", "VERB\r")},
    ]:
        with pytest.raises(ValueError):
            Analyzer(words=words)
    assert morph.analyze("вайбкодерами")[0].lemma == "вайбкодер"


def test_own_words_items_error():
    # Ошибка внутри items() не подменяется ошибкой «не словарь»
    class Broken:
        def items(self):
            raise RuntimeError("нет связи с базой")

    with pytest.raises(RuntimeError, match="нет связи с базой"):
        Analyzer(words=Broken())


def test_own_words_with_surrogate():
    # Непарный суррогат заменяется на U+FFFD, как в запросе
    morph = Analyzer(words={"зу\udcffмер": "геймер"})
    assert morph.analyze("зу\udcffмерами")[0].lemma == "зу\ufffdмер"


def test_pickle(morph):
    analyses = morph.analyze("стали")
    restored_analyses = pickle.loads(pickle.dumps(analyses))
    assert restored_analyses == analyses
    assert [a.feats for a in restored_analyses] == [a.feats for a in analyses]
    assert [a.labels for a in restored_analyses] == [a.labels for a in analyses]
    restored = pickle.loads(pickle.dumps(morph))
    assert restored.path == morph.path
    assert restored.lemmatize(["стали"]) == ["стать"]
    assert pickle.loads(pickle.dumps(Analyzer(str(morph.path)))).path == morph.path
    hedgehog = morph.analyze("ёж")[0]
    # Копия анализатора и разбора - тот же объект: словарь не загружается еще раз
    assert copy.copy(morph) is morph
    assert copy.deepcopy(morph) is morph
    assert copy.deepcopy(hedgehog) is hedgehog
    # Вероятность не входит в равенство: разбор равен своей форме
    cat = morph.analyze("кошка")[0]
    assert cat.prob < 1
    assert cat in cat.forms()
    assert hash(cat) == hash(next(form for form in cat.forms() if form == cat))
    _, (_, state) = hedgehog.__reduce__()
    restored_analysis = rumorph._rumorph._analysis(morph, (*state[:5], 0.5, *state[6:]))
    assert (restored_analysis.prob, restored_analysis.inflect(Case="Gen")) == (0.5, "ежа")
    # Таблица и форма из другого словаря: разбор находится по написанию, лемме и тегу
    assert rumorph._rumorph._analysis(morph, (*state[:7], (0, 0))) == hedgehog
    # Признаки в другом порядке (pickle 0.1.0): «одной» - NumForm и NumType раньше Number
    one = morph.analyze("одной")[0]
    _, (_, one_state) = one.__reduce__()
    old_order = "|".join(sorted(one_state[3].split("|")))
    assert old_order != one_state[3]
    old_state = (*one_state[:3], old_order, *one_state[4:7], None)
    assert rumorph._rumorph._analysis(morph, old_state) == one
    with pytest.raises(ValueError, match="Неизвестный источник"):
        rumorph._rumorph._analysis(morph, (*state[:6], "corpus", *state[7:]))
    with pytest.raises(ValueError, match="сохранен со словарем другой версии"):
        rumorph._rumorph._analysis(morph, (*state[:3], "Case", *state[4:]))


def test_pickle_from_other_dictionary(morph):
    # Разбор, сохраненный со словарем другой версии (в 0.2.0 у сокращения «в» лемма «в»),
    # восстанавливается как сохранен, но без других форм
    analysis = next(a for a in morph.analyze("в") if a.pos == "NOUN")
    restore, (analyzer, state) = analysis.__reduce__()
    old = restore(analyzer, (state[0], "в", *state[2:]))
    assert (old.word, old.lemma, old.pos, old.feats, old.prob) == (
        "в",
        "в",
        "NOUN",
        analysis.feats,
        analysis.prob,
    )
    assert old.forms() == [old]
    assert pickle.loads(pickle.dumps(old)) == old
    # Без других форм разбор согласуется с количеством, только если сам подходит
    table = morph.analyze("стол")[0]
    _, (_, state) = table.__reduce__()
    chair = restore(analyzer, (state[0], "стул", *state[2:]))
    assert (chair.agree(1), chair.inflect(Case="Acc")) == ("стол", "стол")
    with pytest.raises(rumorph.FormNotFoundError):
        chair.agree(5)
    # Тега нет (в 0.2.0 у «Нидерландов» не было рода): берется разбор, у которого признак добавился
    netherlands = morph.analyze("Нидерландов")[0]
    _, (_, state) = netherlands.__reduce__()
    genderless = "|".join(feat for feat in state[3].split("|") if not feat.startswith("Gender="))
    assert restore(analyzer, (*state[:3], genderless, *state[4:7], None)) == netherlands
    # Тега нет и признак другой (в 0.3.0 «будет» - Tense=Pres с пометой futr): разбор с той же
    # леммой и частью речи, у которого совпало больше всего признаков
    will = morph.analyze("будет")[0]
    _, (_, state) = will.__reduce__()
    present = state[3].replace("Tense=Fut", "Tense=Pres")
    old = restore(analyzer, (*state[:3], present, "futr,intr", *state[5:7], None))
    assert (old, old.inflect(Number="Plur")) == (will, "будут")


def test_pickled_analyses_share_tag_objects(morph):
    # Разборы из pickle берут анализатор потока с тем же словарем, а не создают свой
    first = morph.analyze("стали")[0]
    for _ in range(3):
        restored = pickle.loads(pickle.dumps(first))
        assert restored.__reduce__()[1][0] is morph
        assert restored.pos is first.pos
        # Без GIL пометы и признаки - новые объекты: общие замедляли бы потоки
        if getattr(sys, "_is_gil_enabled", lambda: True)():
            assert restored.labels is first.labels
    # Строки тега в pickle - общие объекты: pickle списка разных разборов хранит их один раз
    analyses = [morph.analyze("стали")[0] for _ in range(20)]
    assert pickle.dumps(analyses).count(tag_text(analyses[0]).encode()) == 1


def test_same_file_by_other_path(morph, tmp_path):
    # Тот же файл через «..» или симлинк не загружается еще раз
    text = tag_text(morph.analyze("стали")[0])
    paths = [morph.path.parent / ".." / morph.path.parent.name / morph.path.name]
    link = tmp_path / "link.dict"
    try:
        link.symlink_to(morph.path)
        paths.append(link)
    except OSError:
        pass
    for path in paths:
        assert tag_text(Analyzer(path).analyze("стали")[0]) is text


@pytest.mark.skipif(sys.platform == "win32", reason="Windows не заменяет отображенный файл")
def test_replaced_file_is_loaded_again(morph, tmp_path):
    # Файл, замененный другим с тем же размером и временем изменения, читается заново
    path = tmp_path / "ru.dict"
    shutil.copy(morph.path, path)
    old = Analyzer(path)
    stat = path.stat()
    new = tmp_path / "new.dict"
    new.write_bytes(bytes(stat.st_size))
    os.utime(new, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    new.replace(path)
    with pytest.raises(ValueError, match="неверный формат словаря"):
        Analyzer(path)
    assert old.lemmatize(["стали"]) == ["стать"]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows не удаляет отображенный файл")
def test_deleted_file_keeps_working(morph, tmp_path):
    # Словарь отображен в память: удаленный файл живет, пока жив анализатор
    path = tmp_path / "ru.dict"
    shutil.copy(morph.path, path)
    analyzer = Analyzer(path)
    analysis = analyzer.analyze("стали")[0]
    path.unlink()
    assert analyzer.lemmatize(["стали", "ёжиком"]) == ["стать", "ёжик"]
    # pickle разбора восстанавливает анализатор потока, а не читает удаленный файл
    assert pickle.loads(pickle.dumps(analysis)) == analysis
    assert pickle.loads(pickle.dumps(analyzer)) is analyzer
    # Без разборов в потоке и в другом потоке - словарь, загруженный из этого файла
    blob = pickle.dumps(analysis)
    del analysis
    assert pickle.loads(blob).lemma == "стать"
    assert pickle.loads(pickle.dumps(analyzer)).path == path
    with ThreadPoolExecutor(1) as pool:
        assert pool.submit(pickle.loads, blob).result().lemma == "стать"


def test_own_words_release_file(morph, tmp_path):
    # Копия словаря со своими словами освобождает файл вместе со словарем: в Windows файл
    # удаляется, как только остался только анализатор со словарем пакета
    path = tmp_path / "ru.dict"
    shutil.copy(morph.path, path)
    analyzer = Analyzer(path, words={"вайбкодер": "геймер"})
    assert analyzer.analyze("вайбкодерами")[0].lemma == "вайбкодер"
    del analyzer
    Analyzer()
    path.unlink()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows не удаляет отображенный файл")
def test_deleted_file_with_own_words(morph, tmp_path):
    path = tmp_path / "ru.dict"
    shutil.copy(morph.path, path)
    analyzer = Analyzer(path, words={"вайбкодер": "геймер"})
    blob = pickle.dumps(analyzer.analyze("вайбкодерами")[0])
    path.unlink()
    # В другом потоке ручки анализатора нет: берется словарь, загруженный из этого файла
    with ThreadPoolExecutor(1) as pool:
        assert pool.submit(pickle.loads, blob).result().lemma == "вайбкодер"
    # Словарь файла держит и анализатор со своими словами, когда последним загружен другой
    Analyzer()
    with ThreadPoolExecutor(1) as pool:
        assert pool.submit(pickle.loads, pickle.dumps(analyzer)).result().path == path


def test_pickle_with_many_own_words():
    # Свои слова в pickle - одна строка, и в другом потоке копия словаря находится по ней
    words: dict[str, str | tuple[str, str]] = {
        f"вайбкодер{chr(ord('а') + i // 32)}{chr(ord('а') + i % 32)}": "геймер"
        for i in range(1000)
    }
    words["зечь"] = ("печь", "VERB")
    analyzer = Analyzer(words=words)
    blob = pickle.dumps([analyzer.analyze("зечет")[0], analyzer.analyze("вайбкодербб")[0]])
    with ThreadPoolExecutor(1) as pool:
        verb, noun = pool.submit(pickle.loads, blob).result()
    assert (verb.lemma, verb.pos, noun.lemma) == ("зечь", "VERB", "вайбкодербб")
    assert pickle.loads(pickle.dumps(analyzer)).analyze("вайбкодербб")[0].source == "dictionary"


@pytest.fixture
def fork_tracebacks():
    # Обработчик SIGUSR1 ставится до fork: процесс наследует его и выводит стеки, даже если завис
    # в самом fork (обработчиках after_in_child)
    faulthandler.register(signal.SIGUSR1, all_threads=True)
    yield
    faulthandler.unregister(signal.SIGUSR1)


def child_exit_code(pid: int) -> int | None:
    # Код выхода процесса, созданного fork; если он не вышел за 30 с - стеки его потоков в stderr
    # (`fork_tracebacks`) и None
    deadline = time.monotonic() + 30
    while (done := os.waitpid(pid, os.WNOHANG))[0] == 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    if done[0] == pid:
        return os.waitstatus_to_exitcode(done[1])
    os.kill(pid, signal.SIGUSR1)
    time.sleep(1)
    os.kill(pid, signal.SIGKILL)
    os.waitpid(pid, 0)
    return None


@pytest.mark.skipif(not hasattr(os, "fork"), reason="нет fork")
@pytest.mark.filterwarnings("ignore::DeprecationWarning")
def test_fork_while_loading(morph, tmp_path, fork_tracebacks):
    # Процесс, созданный fork, пока другой поток загружает словарь, не зависает на анализаторе
    path = tmp_path / "ru.dict"
    shutil.copy(morph.path, path)
    stop = threading.Event()

    def load():
        while not stop.is_set():
            Analyzer(path)

    thread = threading.Thread(target=load)
    thread.start()
    try:
        for _ in range(5):
            time.sleep(0.02)
            pid = os.fork()
            if pid == 0:
                os._exit(0 if Analyzer(path).lemmatize(["стали"]) == ["стать"] else 1)
            assert child_exit_code(pid) == 0
    finally:
        stop.set()
        thread.join()


def test_own_words_in_threads():
    # Анализаторы с одними своими словами, созданные одновременно, ждут одну копию словаря
    words = {
        f"вайбкодер{chr(ord('а') + i // 32)}{chr(ord('а') + i % 32)}": "геймер" for i in range(500)
    }
    barrier = threading.Barrier(8)

    def make(_):
        barrier.wait()
        return Analyzer(words=words)

    with ThreadPoolExecutor(8) as pool:
        analyzers = list(pool.map(make, range(8)))
    assert [m.lemmatize(["вайбкодербба"]) for m in analyzers] == [["вайбкодербб"]] * 8
    # Строка своих слов в pickle - общая у анализаторов одной копии
    assert len({id(m.__reduce__()[1][1]) for m in analyzers}) == 1


@pytest.mark.skipif(not hasattr(os, "fork"), reason="нет fork")
@pytest.mark.filterwarnings("ignore::DeprecationWarning")
def test_fork_while_building_own_words(morph, fork_tracebacks):
    # Процесс, созданный fork, пока другой поток собирает копию со своими словами, не ждет ее:
    # два набора слов по очереди - копия каждый раз собирается заново
    sets = [
        {
            f"вайбкодер{letter}{chr(ord('а') + i // 32)}{chr(ord('а') + i % 32)}": "геймер"
            for i in range(300)
        }
        for letter in "аб"
    ]
    stop = threading.Event()

    def build():
        number = 0
        while not stop.is_set():
            Analyzer(words=sets[number % 2])
            number += 1

    thread = threading.Thread(target=build)
    thread.start()
    try:
        for _ in range(5):
            time.sleep(0.02)
            pid = os.fork()
            if pid == 0:
                lemmas = [
                    Analyzer(words=w).lemmatize([f"вайбкодер{x}ааа"])
                    for w, x in zip(sets, "аб", strict=True)
                ]
                os._exit(0 if lemmas == [["вайбкодерааа"], ["вайбкодербаа"]] else 1)
            assert child_exit_code(pid) == 0
    finally:
        stop.set()
        thread.join()


@pytest.mark.skipif(not hasattr(os, "fork"), reason="нет fork")
@pytest.mark.filterwarnings("ignore::DeprecationWarning")
def test_fork_while_building_models(morph, tmp_path, fork_tracebacks):
    # Процесс, созданный fork, пока другой поток строит контекстную модель и модель класса
    # парадигмы, не зависает на них: два файла словаря по очереди - модели каждый раз строятся заново
    paths = [tmp_path / f"{name}.dict" for name in "ab"]
    for path in paths:
        shutil.copy(morph.path, path)
    stop = threading.Event()

    def build():
        number = 0
        while not stop.is_set():
            analyzer = Analyzer(paths[number % 2])
            analyzer.analyze_sentence(["Я", "читаю"])
            analyzer.analyze("зкчитать")
            number += 1

    thread = threading.Thread(target=build)
    thread.start()
    try:
        for _ in range(10):
            time.sleep(0.013)
            pid = os.fork()
            if pid == 0:
                analyzers = [Analyzer(path) for path in paths]
                sentences = [analyzer.analyze_sentence(["Я", "читаю"]) for analyzer in analyzers]
                guessed = [analyzer.analyze("зкчитать")[0].lemma for analyzer in analyzers]
                ok = (
                    all(len(sentence) == 2 for sentence in sentences)
                    and guessed == ["зкчитать"] * 2
                )
                os._exit(0 if ok else 1)
            assert child_exit_code(pid) == 0
    finally:
        stop.set()
        thread.join()


FORK_AT_FIRST_USE = """
import os, pathlib, pickle, sys, threading, time  # pathlib: первый импорт сам держит замок
import anyseg, rumorph

path = os.path.join(os.path.dirname(rumorph.__file__), "data", "ru.dict")
analyzer = rumorph.Analyzer(path)
documents = [anyseg.Segmenter("ru").segment("Мама мыла раму.") for _ in range(51)]

def annotate():
    analyzer.annotate(documents.pop())

def save():
    assert str(pickle.loads(pickle.dumps(analyzer)).path) == path

work = globals()[sys.argv[1]]
sys.setswitchinterval(1e-6)
thread = threading.Thread(target=work)
thread.start()
children = []
while thread.is_alive() and len(children) < 50:
    pid = os.fork()
    if pid == 0:
        work()
        os._exit(0)
    children.append(pid)
failed = 0
deadline = time.monotonic() + 10
while children and time.monotonic() < deadline:
    for child in children[:]:
        pid, status = os.waitpid(child, os.WNOHANG)
        if pid:
            children.remove(child)
            failed += status != 0
    time.sleep(0.001)
for pid in children:
    os.kill(pid, 9)
sys.exit(f"зависло {len(children)}, упало {failed}" if children or failed else 0)
"""


@pytest.mark.skipif(not hasattr(os, "fork"), reason="нет fork")
@pytest.mark.parametrize("work", ["annotate", "save"])
def test_fork_while_a_thread_works_for_the_first_time(work):
    # Созданное один раз в процессе создается заново только в новом процессе
    command = [sys.executable, "-W", "ignore", "-c", FORK_AT_FIRST_USE, work]
    for _ in range(5):
        subprocess.run(command, check=True)


def test_relative_path_pickles(morph, tmp_path, monkeypatch):
    # Путь хранится абсолютным: pickle работает в другом рабочем каталоге
    (tmp_path / "ru.dict").symlink_to(morph.path)
    monkeypatch.chdir(tmp_path)
    relative = Analyzer("ru.dict")
    assert relative.path == tmp_path / "ru.dict"
    data = pickle.dumps(relative.analyze("стали")[0])
    monkeypatch.chdir(tmp_path.parent)
    assert pickle.loads(data).lemma == "стать"


@pytest.mark.parametrize(
    ("call", "message"),
    [
        (lambda morph: morph.analyze(123), "Слово должно быть строкой, а не int"),
        (lambda morph: morph.is_known(None), "Слово должно быть строкой, а не NoneType"),
        (lambda morph: morph.lemmatize(5), "Ожидается набор слов, а не int"),
        (
            lambda morph: Analyzer(123),
            "Путь к словарю должен быть строкой или os.PathLike, а не int",
        ),
        (lambda morph: Analyzer(verify=1), "Параметр verify должен быть bool, а не int"),
        (
            lambda morph: morph.annotate(anyseg.Segmenter("ru").segment("Мы"), context="да"),
            "Параметр context должен быть bool, а не str",
        ),
    ],
)
def test_type_errors_in_russian(morph, call, message):
    with pytest.raises(TypeError, match=message):
        call(morph)


def test_surrogates_replaced(morph):
    # Непарный суррогат не роняет пакетный разбор: он заменяется на U+FFFD
    assert morph.lemmatize(["кот", "\ud800", "стали"])[::2] == ["кот", "стать"]
    assert morph.analyze("кот\udc00")[0].word == "кот�"
    assert not morph.is_known("\ud800")


def test_lemmatize_shares_strings(morph):
    first, second = morph.lemmatize(["стали", "стали"])
    assert first is second
