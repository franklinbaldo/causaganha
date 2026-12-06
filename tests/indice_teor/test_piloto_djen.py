from causaganha.indice_teor.piloto_djen import clean


def test_clean_preserves_order_and_word_boundary() -> None:
    assert clean("prescrição<br>intercorrente&nbsp; agora") == "prescrição intercorrente agora"
