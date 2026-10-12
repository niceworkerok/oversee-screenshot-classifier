"""What an administrator types on the People pages.

Plain forms rather than ModelForms over the Django user. Making an account
touches two tables, and a ModelForm that saved one of them would have to be
talked out of it; `services.create_account` does both in a transaction, so
these exist to validate and nothing else.

Passwords are asked for once, not twice. An administrator is setting somebody
else's first password and will have to pass it on anyway, so a typo surfaces
within minutes and the fix is the reset on the same page. A confirmation field
would be guarding against a mistake that is already cheap to undo.
"""

from __future__ import annotations

from django import forms
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.validators import UnicodeUsernameValidator

from apps.accounts.models import Role
from apps.common.validators import validate_timezone


class PasswordField(forms.CharField):
    """A password, checked against the project's password rules.

    strip=False, because a trailing space is part of a password. Stripping it
    would store something other than what was typed and the person would be
    locked out by their own keyboard.
    """

    def __init__(self, **kwargs: object) -> None:
        kwargs.setdefault("widget", forms.PasswordInput(attrs={"autocomplete": "new-password"}))
        kwargs.setdefault("strip", False)
        super().__init__(**kwargs)  # type: ignore[arg-type]

    def clean(self, value: object) -> str:
        password = super().clean(value)
        validate_password(password)
        return str(password)


class NewAccountForm(forms.Form):
    """Someone who can sign in."""

    username = forms.CharField(max_length=150, validators=[UnicodeUsernameValidator()])
    password = PasswordField()
    role = forms.ChoiceField(choices=Role.choices, initial=Role.SUPERVISOR)
    display_timezone = forms.CharField(
        label="Timezone",
        max_length=64,
        initial="UTC",
        validators=[validate_timezone],
        help_text="Such as Europe/London. Storage stays UTC either way.",
    )

    def clean_username(self) -> str:
        """Refuse a name that is already taken, however it is capitalised.

        Django's own uniqueness is case-sensitive, so "Boss" and "boss" are
        two accounts. Two people who both believe they are boss is not a
        state worth supporting.
        """
        name: str = self.cleaned_data["username"]
        if User.objects.filter(username__iexact=name).exists():
            raise forms.ValidationError("Somebody already signs in with that name.")
        return name


class ProfileForm(forms.Form):
    """What an administrator may change about an existing account."""

    role = forms.ChoiceField(choices=Role.choices)
    display_timezone = forms.CharField(
        label="Timezone",
        max_length=64,
        validators=[validate_timezone],
        help_text="Such as Europe/London. Storage stays UTC either way.",
    )


class NewPasswordForm(forms.Form):
    password = PasswordField(label="New password")
