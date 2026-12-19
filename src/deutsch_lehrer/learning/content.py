"""Built-in B2 teaching content (connectors, grammar) usable without any LLM call."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Connector:
    word: str
    meaning: str
    kind: str  # word-order class
    note: str
    example: str  # German sentence containing the connector exactly once
    translation: str


# Word-order classes
SUB = "Nebensatz: Verb am Ende"
POS1 = "Adverb: Verb direkt danach (Position 1)"
POS0 = "Position 0: normale Wortstellung danach"
TWO = "zweiteilig"

CONNECTORS: tuple[Connector, ...] = (
    Connector("obwohl", "although", SUB, "Gegensatz/Einräumung",
              "Er ging zur Arbeit, obwohl er Fieber hatte.",
              "He went to work although he had a fever."),
    Connector("trotzdem", "nevertheless / anyway", POS1, "Gegensatz, Hauptsatz",
              "Es regnete stark, trotzdem fand das Konzert statt.",
              "It was raining heavily; the concert took place anyway."),
    Connector("deshalb", "therefore / that's why", POS1, "Folge",
              "Die Mieten steigen, deshalb ziehen viele an den Stadtrand.",
              "Rents are rising, that's why many people move to the outskirts."),
    Connector("infolgedessen", "as a consequence", POS1, "Folge, formell",
              "Die Nachfrage sank, infolgedessen wurden Stellen abgebaut.",
              "Demand fell; as a consequence, jobs were cut."),
    Connector("zumal", "especially since", SUB, "zusätzliche Begründung",
              "Ich bleibe heute zu Hause, zumal ich noch viel zu tun habe.",
              "I'm staying at home today, especially since I still have a lot to do."),
    Connector("sofern", "provided that", SUB, "Bedingung",
              "Wir beginnen pünktlich, sofern alle rechtzeitig da sind.",
              "We will start on time, provided everyone is there on time."),
    Connector("indem", "by (doing)", SUB, "Mittel/Art und Weise",
              "Man spart Energie, indem man die Heizung herunterdreht.",
              "You save energy by turning down the heating."),
    Connector("sodass", "so that (result)", SUB, "Folge",
              "Der Zug hatte Verspätung, sodass ich den Termin verpasste.",
              "The train was late, so that I missed the appointment."),
    Connector("wohingegen", "whereas", SUB, "Gegenüberstellung",
              "Mein Bruder liebt Mathematik, wohingegen ich Sprachen bevorzuge.",
              "My brother loves maths, whereas I prefer languages."),
    Connector("damit", "so that (purpose)", SUB, "Zweck",
              "Sie spricht langsam, damit alle sie verstehen.",
              "She speaks slowly so that everyone understands her."),
    Connector("dennoch", "nonetheless", POS1, "Gegensatz, formell",
              "Das Projekt war teuer, dennoch hat es sich gelohnt.",
              "The project was expensive; nonetheless, it was worth it."),
    Connector("folglich", "consequently", POS1, "Folge, formell",
              "Er hat die Frist versäumt, folglich wurde sein Antrag abgelehnt.",
              "He missed the deadline; consequently, his application was rejected."),
    Connector("stattdessen", "instead", POS1, "Alternative",
              "Wir fliegen nicht, stattdessen fahren wir mit dem Zug.",
              "We are not flying; instead we are taking the train."),
    Connector("falls", "in case / if", SUB, "Bedingung",
              "Ruf mich an, falls du Hilfe brauchst.",
              "Call me in case you need help."),
    Connector("während", "while / whereas", SUB, "Gleichzeitigkeit oder Gegensatz",
              "Während die Kosten steigen, bleiben die Löhne gleich.",
              "While costs are rising, wages remain the same."),
    Connector("sowohl ... als auch", "both ... and", TWO, "Aufzählung",
              "Die Stelle erfordert sowohl Erfahrung als auch Flexibilität.",
              "The position requires both experience and flexibility."),
    Connector("weder ... noch", "neither ... nor", TWO, "doppelte Verneinung",
              "Er hat weder angerufen noch eine Nachricht geschickt.",
              "He neither called nor sent a message."),
    Connector("je ... desto", "the more ... the more", TWO,
              "je + Nebensatz (Verb am Ende), desto + Verb direkt danach",
              "Je früher wir anfangen, desto schneller sind wir fertig.",
              "The sooner we start, the sooner we'll be finished."),
    Connector("nicht nur ... sondern auch", "not only ... but also", TWO, "Steigerung",
              "Das Programm ist nicht nur günstig, sondern auch effizient.",
              "The programme is not only cheap but also efficient."),
    Connector("aber", "but", POS0, "Gegensatz, Position 0",
              "Die Idee ist gut, aber die Umsetzung ist schwierig.",
              "The idea is good, but the implementation is difficult."),
)


@dataclass(frozen=True)
class QuizItem:
    question: str
    options: tuple[str, ...]
    answer: int
    explanation: str


@dataclass(frozen=True)
class GrammarTopic:
    key: str
    title: str
    explanation_en: str
    explanation_de: str
    quiz: tuple[QuizItem, ...]


GRAMMAR: tuple[GrammarTopic, ...] = (
    GrammarTopic(
        "k2", "Konjunktiv II",
        "Use Konjunktiv II for unreal wishes, hypotheses and polite requests. Most verbs use "
        "würde + infinitive (Ich würde gern kommen). Common verbs have their own forms: "
        "wäre, hätte, könnte, müsste, dürfte, sollte, wüsste, käme, ginge. "
        "Past: hätte/wäre + Partizip II (Wenn ich das gewusst hätte, ...).",
        "Der Konjunktiv II drückt Irreales, Wünsche und Höflichkeit aus. Meist: würde + "
        "Infinitiv. Eigene Formen: wäre, hätte, könnte, müsste, wüsste, käme. Vergangenheit: "
        "hätte/wäre + Partizip II.",
        (
            QuizItem("Wenn ich mehr Zeit ___, würde ich einen Kurs besuchen.",
                     ("habe", "hätte", "hatte", "haben"), 1,
                     "Unreal condition in the present → Konjunktiv II: hätte."),
            QuizItem("___ Sie mir bitte helfen?", ("Können", "Könnten", "Konnten", "Kannst"), 1,
                     "Polite request → Konjunktiv II: Könnten Sie ...?"),
            QuizItem("Wenn er pünktlich gewesen ___, hätte er den Zug erreicht.",
                     ("wäre", "hätte", "war", "ist"), 0,
                     "Past unreal with 'sein' verbs: wäre + gewesen."),
        ),
    ),
    GrammarTopic(
        "passiv", "Passiv (Vorgangs- & Zustandspassiv)",
        "Process passive: werden + Partizip II (Das Haus wird renoviert). The agent uses von + "
        "Dativ, a means uses durch + Akk. Past: wurde + Partizip II; Perfekt: ist ... worden. "
        "With modal verbs: muss renoviert werden. State passive: sein + Partizip II (Das "
        "Fenster ist geöffnet).",
        "Vorgangspassiv: werden + Partizip II, Perfekt: ist ... worden. Mit Modalverb: "
        "muss ... werden. Zustandspassiv: sein + Partizip II.",
        (
            QuizItem("Der Bericht ___ gestern vom Team fertiggestellt.",
                     ("wird", "wurde", "ist", "hat"), 1,
                     "Past process passive: wurde + Partizip II."),
            QuizItem("Die Straße ist letztes Jahr erneuert ___.",
                     ("geworden", "worden", "gewesen", "werden"), 1,
                     "Passive Perfekt uses 'worden', not 'geworden'."),
            QuizItem("Die Formulare müssen bis Freitag ___ werden.",
                     ("abgeben", "abgegeben", "abzugeben", "gab ab"), 1,
                     "Modal + passive: Partizip II + werden."),
        ),
    ),
    GrammarTopic(
        "relativ", "Relativsätze",
        "Relative pronouns agree with the noun in gender and number; their case comes from the "
        "relative clause. Dative plural is 'denen', genitive is 'dessen/deren'. With prepositions, "
        "the preposition goes first: der Kollege, mit dem ich arbeite. The verb goes to the end.",
        "Das Relativpronomen richtet sich in Genus und Numerus nach dem Bezugswort, der Kasus "
        "kommt aus dem Relativsatz. Dativ Plural: denen; Genitiv: dessen/deren.",
        (
            QuizItem("Das ist die Firma, bei ___ ich mich beworben habe.",
                     ("die", "der", "denen", "deren"), 1,
                     "bei + Dativ, die Firma (feminine) → der."),
            QuizItem("Die Kollegen, mit ___ ich arbeite, sind sehr hilfsbereit.",
                     ("die", "denen", "deren", "den"), 1,
                     "mit + Dativ plural → denen."),
            QuizItem("Der Autor, ___ Buch ich gelesen habe, kommt aus Wien.",
                     ("der", "dessen", "deren", "dem"), 1,
                     "Possessive (genitive) for a masculine noun → dessen."),
        ),
    ),
    GrammarTopic(
        "ndekl", "n-Deklination",
        "Some masculine nouns add -(e)n in every case except nominative singular: der Kollege → "
        "den/dem/des Kollegen; der Student, der Mensch, der Kunde, der Nachbar, der Präsident. "
        "A few also add -s in the genitive: des Namens, des Gedankens.",
        "Einige maskuline Nomen bekommen in allen Kasus außer Nominativ Singular -(e)n: der "
        "Kollege → den Kollegen. Beispiele: Student, Mensch, Kunde, Nachbar, Präsident.",
        (
            QuizItem("Ich habe gestern mit dem ___ gesprochen.",
                     ("Kunde", "Kunden", "Kundes", "Kundem"), 1, "Dative of der Kunde → dem Kunden."),
            QuizItem("Kennst du den neuen ___?",
                     ("Nachbar", "Nachbarn", "Nachbars", "Nachbaren"), 1,
                     "Accusative of der Nachbar → den Nachbarn."),
            QuizItem("Das ist die Meinung des ___.",
                     ("Experte", "Experten", "Expertes", "Experts"), 1,
                     "Genitive of der Experte → des Experten."),
        ),
    ),
    GrammarTopic(
        "nomverb", "Nomen-Verb-Verbindungen",
        "Fixed noun + verb pairs where the verb carries little meaning: eine Entscheidung "
        "treffen, in Frage kommen, zur Verfügung stehen, Kritik üben an, einen Antrag stellen, "
        "Rücksicht nehmen auf. They are typical of formal and written German.",
        "Feste Verbindungen aus Nomen und Verb mit wenig Eigenbedeutung des Verbs: eine "
        "Entscheidung treffen, zur Verfügung stehen, einen Antrag stellen.",
        (
            QuizItem("Wir müssen bis Montag eine Entscheidung ___.",
                     ("machen", "treffen", "tun", "geben"), 1, "eine Entscheidung treffen."),
            QuizItem("Der Raum steht Ihnen ab 9 Uhr zur ___.",
                     ("Hilfe", "Verfügung", "Wahl", "Seite"), 1, "zur Verfügung stehen."),
            QuizItem("Sie hat beim Amt einen Antrag ___.",
                     ("gemacht", "gestellt", "gelegt", "gesetzt"), 1, "einen Antrag stellen."),
        ),
    ),
    GrammarTopic(
        "praep", "Verben mit Präpositionen",
        "Many verbs take a fixed preposition with a fixed case: sich interessieren für + Akk, "
        "teilnehmen an + Dat, sich beschäftigen mit + Dat, abhängen von + Dat, sich bewerben um + "
        "Akk. Question/pronoun forms: wofür? dafür, woran? daran (for things).",
        "Viele Verben haben eine feste Präposition mit festem Kasus: sich interessieren für + "
        "Akk, teilnehmen an + Dat. Für Sachen: wofür?/dafür, woran?/daran.",
        (
            QuizItem("Ich bewerbe mich ___ die Stelle als Projektleiter.",
                     ("für", "um", "auf", "an"), 1, "sich bewerben um + Akkusativ."),
            QuizItem("Das hängt ___ den Kosten ab.", ("an", "auf", "von", "mit"), 2,
                     "abhängen von + Dativ."),
            QuizItem("___ denkst du gerade? – An meine Prüfung.",
                     ("Worüber", "Woran", "Wofür", "Wovon"), 1, "denken an → woran?"),
        ),
    ),
    GrammarTopic(
        "partizip", "Partizipialattribute",
        "A participle can stand before a noun like an adjective: die steigenden Preise (Partizip "
        "I = active, ongoing), die gestiegenen Preise (Partizip II = completed/passive). They "
        "replace relative clauses in formal German: die im Jahr 2020 eingeführte Regel.",
        "Partizip I (aktiv, gleichzeitig): die steigenden Preise. Partizip II (passiv/"
        "abgeschlossen): die gestiegenen Preise. Ersetzt Relativsätze im formellen Stil.",
        (
            QuizItem("Die ___ Kinder spielten im Garten. (lachen)",
                     ("gelachten", "lachenden", "lachende", "gelacht"), 1,
                     "Ongoing action → Partizip I + adjective ending: lachenden."),
            QuizItem("Das ___ Formular liegt auf dem Tisch. (ausfüllen, schon erledigt)",
                     ("ausfüllende", "ausgefüllte", "ausgefüllten", "ausfüllend"), 1,
                     "Completed/passive → Partizip II: das ausgefüllte Formular."),
            QuizItem("Die ___ Mieten belasten viele Familien. (steigen, noch im Gange)",
                     ("gestiegenen", "steigenden", "steigende", "gestiegene"), 1,
                     "Ongoing → Partizip I, plural after die: steigenden."),
        ),
    ),
    GrammarTopic(
        "modal", "Subjektive Modalverben",
        "Modal verbs can express how sure the speaker is: muss (almost certain), dürfte "
        "(probable), kann/könnte (possible), soll (I've heard that ...), will (he claims that "
        "...). Past: Er muss den Zug verpasst haben.",
        "Modalverben drücken Vermutungen aus: muss (fast sicher), dürfte (wahrscheinlich), "
        "könnte (möglich), soll (Hörensagen), will (Behauptung des Subjekts).",
        (
            QuizItem("Er ___ krank sein – er ist heute nicht gekommen. (fast sicher)",
                     ("kann", "muss", "soll", "will"), 1, "Strong assumption → muss."),
            QuizItem("Der Politiker ___ von nichts gewusst haben. (er behauptet es)",
                     ("soll", "will", "muss", "darf"), 1, "Subject's own claim → will."),
            QuizItem("Das Restaurant ___ sehr gut sein. (man sagt es)",
                     ("will", "soll", "muss", "dürfte"), 1, "Hearsay → soll."),
        ),
    ),
)

GRAMMAR_BY_KEY = {g.key: g for g in GRAMMAR}
CONNECTOR_KIND_OPTIONS = (SUB, POS1, POS0, TWO)
