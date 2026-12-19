from mailer.llm.parser import parse_classification_response


def test_parse_plain_json_array():
    text = '[{"id":"m1","category":"Promotions","confidence":0.9,"reason":"promo"}]'
    out = parse_classification_response(text)
    assert out[0]["message_id"] == "m1"
    assert out[0]["category"] == "Promotions"


def test_parse_fenced_json_with_prose():
    text = """Here you go:\n```json\n{\"results\":[{\"message_id\":\"m2\",\"category\":\"NotReal\",\"confidence\":2}]}\n```"""
    out = parse_classification_response(text)
    assert out[0]["message_id"] == "m2"
    assert out[0]["category"] == "Unknown"
    assert out[0]["confidence"] == 1.0
