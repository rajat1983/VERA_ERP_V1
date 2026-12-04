from utils.shop_type import label, normalize, requires_batch_expiry


def test_shop_type_normalize_and_medicine_batch():
    assert normalize("Medicine") == "medicine"
    assert normalize("unknown") == "general"
    assert label("grocery") == "Grocery store"
    assert requires_batch_expiry("medicine")
    assert not requires_batch_expiry("general")
    assert not requires_batch_expiry("bookstore")
