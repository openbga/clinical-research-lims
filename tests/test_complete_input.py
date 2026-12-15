"""Overlong input must reach the validation error without a silent browser edit."""

import pytest
from django import forms

from core.forms import StyledForm


@pytest.mark.parametrize("widget", [forms.TextInput, forms.NumberInput, forms.Textarea])
def test_limit_applies_to_the_whole_submitted_and_redisplayed_value(widget):
    class ReadingForm(StyledForm, forms.Form):
        value = forms.CharField(widget=widget, max_length=4)

    form = ReadingForm({"value": "1.234", "barcode": "AB0001"})
    form.fields["barcode"] = forms.CharField(max_length=5)
    for name, actual in form.data.items():
        assert form.has_error(name, "max_length")
        markup = str(form[name])
        assert "maxlength=" not in markup
        assert actual in markup
    assert ReadingForm({"value": "1.23"}).is_valid()
