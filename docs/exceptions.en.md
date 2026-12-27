# Exceptions

The library raises built-in Python exceptions and one of its own, `FormNotFoundError`, a subclass of `LookupError`. It is available from `rumorph`.

| Exception | Built-in class | When it is raised |
| :-------- | :------------- | :---------------- |
| `FormNotFoundError` | `LookupError` | The lexeme has no form with the requested features ([`inflect`](inflection.md#inflect)) or no form that agrees with the number, or the word does not agree with numbers ([`agree`](inflection.md#agree)) |
| `ValueError` | - | The feature, the value or the label is not in the dictionary (`inflect`); the number is infinite or NaN (`agree`); the file is not a ruMorph dictionary or is damaged ([`Analyzer`](analyzer.md)); an [own word](analyzer.md#words) has no sample in the dictionary, its sample is ambiguous, the word does not inflect like it, is empty or contains a space (`Analyzer(words=...)`); the dictionary has no context model ([`analyze_sentence`](analyzer.md#analyze_sentence), [`annotate`](analyzer.md#annotate)); the sentences of a document do not run in order over all its words (`annotate`) |
| `TypeError` | - | An argument of the wrong type: a word or a feature value that is not a string, a number argument that is not a number, a dictionary path that is neither a string nor `PathLike`, a string instead of a collection of words ([`analyze_many`](analyzer.md#analyze_many), [`lemmatize`](analyzer.md#lemmatize), [`analyze_sentence`](analyzer.md#analyze_sentence)) or of labels (`inflect`), a label that is not a string, [own words](analyzer.md#words) that are not a mapping of strings (`Analyzer(words=...)`), an object that is not a document, forms of a document that are not strings or a word number that is not an integer ([`annotate`](analyzer.md#annotate)) |
| `FileNotFoundError` | `OSError` | The dictionary file does not exist (`Analyzer`) |
| `PermissionError`, `IsADirectoryError` and others | `OSError` | The dictionary file cannot be read (`Analyzer`) |

Exception messages are in Russian.

=== "Code"

    ``` python
    from rumorph import Analyzer, FormNotFoundError

    morph = Analyzer()
    try:
        morph.analyze("молоко")[0].agree(5)
    except FormNotFoundError as e:
        print(type(e).__name__, isinstance(e, LookupError))
    try:
        morph.analyze("кошка")[0].inflect(Case="Genitive")
    except ValueError as e:
        print(e)
    ```

=== "Result"

    ```
    FormNotFoundError True
    Неизвестное значение признака Case: Genitive; есть Acc, Dat, Gen, Ins, Loc, Nom, Par, Voc
    ```
