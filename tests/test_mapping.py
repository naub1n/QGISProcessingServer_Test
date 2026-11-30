from __future__ import annotations

from app.registry.mapping import output_to_description, parameter_to_input


def test_number_integer_with_bounds_and_dbl_max_ignored():
    i = parameter_to_input("number", name="n", title="N", is_integer=True, minimum=0, maximum=1.7e308)
    assert i["schema"]["type"] == "integer"
    assert i["schema"]["minimum"] == 0
    assert "maximum" not in i["schema"]


def test_enum_and_optional():
    i = parameter_to_input("enum", name="e", title="E", options=["a", "b"], optional=True)
    assert i["minOccurs"] == 0
    assert i["schema"]["enum"] == [0, 1]
    assert i["schema"]["x-enumLabels"] == ["a", "b"]


def test_enum_with_static_strings_is_string():
    i = parameter_to_input(
        "enum", name="e", title="E", options=["a", "b"], default="b", static_strings=True
    )
    assert i["schema"]["type"] == "string"
    assert i["schema"]["enum"] == ["a", "b"]
    assert i["schema"]["default"] == "b"


def test_multiple_enum_with_static_strings():
    i = parameter_to_input(
        "enum", name="e", title="E", options=["a", "b"], default="a", multiple=True, static_strings=True
    )
    assert i["schema"]["items"]["type"] == "string"
    assert i["schema"]["default"] == ["a"]


def test_multiple_layers_become_array():
    i = parameter_to_input("source", name="l", title="L", multiple=True)
    assert i["schema"]["type"] == "array"


def test_unknown_type_is_permissive_and_flagged():
    i = parameter_to_input("whatever", name="x", title="X")
    assert i["schema"]["x-qgis"]["unmapped"] is True


def test_destination_output_keeps_extension():
    o = output_to_description("outputVector", name="OUTPUT", title="Sortie", default_extension="gpkg")
    assert o["schema"]["x-qgis"]["defaultExtension"] == "gpkg"
