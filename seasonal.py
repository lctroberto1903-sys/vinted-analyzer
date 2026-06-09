"""Calendario stagionale curato: cosa tende a cercarsi su Vinted mese per mese.

Serve come punto di partenza "a freddo" per la sezione Trend, prima che
si accumuli abbastanza storico reale tramite il campionamento periodico.
Le keyword sono pensate per il mercato italiano dell'abbigliamento second-hand.
"""

SEASONAL_KEYWORDS = {
    1: {"name": "Gennaio", "keywords": [
        {"keyword": "piumino", "label": "Piumini invernali"},
        {"keyword": "stivali", "label": "Stivali"},
        {"keyword": "maglione lana", "label": "Maglioni di lana"},
        {"keyword": "sciarpa", "label": "Sciarpe e accessori invernali"},
        {"keyword": "felpa", "label": "Felpe"},
    ]},
    2: {"name": "Febbraio", "keywords": [
        {"keyword": "cappotto", "label": "Cappotti"},
        {"keyword": "giacca pelle", "label": "Giacche di pelle"},
        {"keyword": "stivaletti", "label": "Stivaletti"},
        {"keyword": "maglione", "label": "Maglioni"},
        {"keyword": "tuta", "label": "Tute"},
    ]},
    3: {"name": "Marzo", "keywords": [
        {"keyword": "trench", "label": "Trench e giacche di mezza stagione"},
        {"keyword": "sneakers", "label": "Sneakers"},
        {"keyword": "jeans", "label": "Jeans"},
        {"keyword": "camicia", "label": "Camicie"},
        {"keyword": "borsa", "label": "Borse"},
    ]},
    4: {"name": "Aprile", "keywords": [
        {"keyword": "vestito primaverile", "label": "Vestiti primaverili"},
        {"keyword": "giacca jeans", "label": "Giacche di jeans"},
        {"keyword": "sandali", "label": "Sandali"},
        {"keyword": "gonna", "label": "Gonne"},
        {"keyword": "t-shirt", "label": "T-shirt"},
    ]},
    5: {"name": "Maggio", "keywords": [
        {"keyword": "vestito estivo", "label": "Vestiti estivi"},
        {"keyword": "shorts", "label": "Shorts e bermuda"},
        {"keyword": "occhiali da sole", "label": "Occhiali da sole"},
        {"keyword": "sandali", "label": "Sandali"},
        {"keyword": "borsa mare", "label": "Borse da mare"},
    ]},
    6: {"name": "Giugno", "keywords": [
        {"keyword": "costume da bagno", "label": "Costumi da bagno"},
        {"keyword": "sandali", "label": "Sandali"},
        {"keyword": "occhiali da sole", "label": "Occhiali da sole"},
        {"keyword": "shorts", "label": "Shorts e bermuda"},
        {"keyword": "vestito estivo", "label": "Vestiti estivi"},
        {"keyword": "borsa mare", "label": "Borse da mare"},
        {"keyword": "infradito", "label": "Infradito"},
    ]},
    7: {"name": "Luglio", "keywords": [
        {"keyword": "costume da bagno", "label": "Costumi da bagno"},
        {"keyword": "top crop", "label": "Top e crop top"},
        {"keyword": "cappello paglia", "label": "Cappelli di paglia"},
        {"keyword": "infradito", "label": "Infradito"},
        {"keyword": "vestito leggero", "label": "Vestiti leggeri"},
    ]},
    8: {"name": "Agosto", "keywords": [
        {"keyword": "costume da bagno", "label": "Costumi da bagno"},
        {"keyword": "kimono mare", "label": "Copricostumi e kimono da mare"},
        {"keyword": "sandali bassi", "label": "Sandali bassi"},
        {"keyword": "occhiali da sole", "label": "Occhiali da sole"},
        {"keyword": "shorts jeans", "label": "Shorts di jeans"},
    ]},
    9: {"name": "Settembre", "keywords": [
        {"keyword": "giacca jeans", "label": "Giacche di jeans"},
        {"keyword": "felpa", "label": "Felpe"},
        {"keyword": "stivaletti", "label": "Stivaletti"},
        {"keyword": "jeans", "label": "Jeans"},
        {"keyword": "maglione leggero", "label": "Maglioni leggeri"},
    ]},
    10: {"name": "Ottobre", "keywords": [
        {"keyword": "giacca", "label": "Giacche di mezza stagione"},
        {"keyword": "stivali", "label": "Stivali"},
        {"keyword": "maglione", "label": "Maglioni"},
        {"keyword": "felpa con cappuccio", "label": "Felpe con cappuccio"},
        {"keyword": "borsa autunno", "label": "Borse autunnali"},
    ]},
    11: {"name": "Novembre", "keywords": [
        {"keyword": "piumino", "label": "Piumini invernali"},
        {"keyword": "cappotto", "label": "Cappotti"},
        {"keyword": "stivali", "label": "Stivali"},
        {"keyword": "maglione lana", "label": "Maglioni di lana"},
        {"keyword": "guanti", "label": "Guanti e accessori invernali"},
    ]},
    12: {"name": "Dicembre", "keywords": [
        {"keyword": "piumino", "label": "Piumini invernali"},
        {"keyword": "maglione natalizio", "label": "Maglioni natalizi"},
        {"keyword": "vestito elegante", "label": "Vestiti eleganti per le feste"},
        {"keyword": "stivali", "label": "Stivali"},
        {"keyword": "sciarpa", "label": "Sciarpe e accessori invernali"},
    ]},
}


def get_seasonal_keywords(month: int) -> dict:
    return SEASONAL_KEYWORDS.get(month, SEASONAL_KEYWORDS[1])
