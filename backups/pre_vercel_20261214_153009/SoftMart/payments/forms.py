from django import forms
from django.core.validators import RegexValidator
from django.utils import timezone
from decimal import Decimal


class ManualBkashPaymentForm(forms.Form):
    payment_method = forms.ChoiceField(
        choices=[('bkash', 'bKash'), ('nagad', 'Nagad')],
        required=False,
        widget=forms.Select(attrs={'class': 'form-select'}),
    )
    sender_number = forms.CharField(
        max_length=20,
        validators=[RegexValidator(r'^01[3-9]\d{8}$', 'Enter a valid 11-digit Bangladesh mobile number.')],
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': '01XXXXXXXXX', 'autocomplete': 'tel'}),
    )
    transaction_id = forms.CharField(
        max_length=64,
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Enter the transaction ID'}),
    )
    amount = forms.DecimalField(
        max_digits=10, decimal_places=2, min_value=Decimal('0.01'),
        widget=forms.NumberInput(attrs={'class': 'form-control', 'min': '0', 'step': '0.01'}),
    )
    payment_datetime = forms.DateTimeField(
        input_formats=['%Y-%m-%dT%H:%M', '%Y-%m-%d %H:%M:%S'],
        widget=forms.DateTimeInput(attrs={'class': 'form-control', 'type': 'datetime-local'}, format='%Y-%m-%dT%H:%M'),
    )
    def clean_transaction_id(self):
        value = self.cleaned_data['transaction_id'].strip().upper()
        if not value or len(value) < 6 or not value.replace('-', '').isalnum():
            raise forms.ValidationError('Enter a valid bKash transaction ID.')
        return value

    def clean_payment_datetime(self):
        value = self.cleaned_data['payment_datetime']
        if value > timezone.now():
            raise forms.ValidationError('Payment date and time cannot be in the future.')
        return value
