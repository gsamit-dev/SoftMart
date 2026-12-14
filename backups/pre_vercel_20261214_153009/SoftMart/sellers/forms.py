import re
from django import forms
from django.forms import inlineformset_factory
from django.utils import timezone

from catalog.models import Product, ProductFeature
from products.models import SoftProduct
from .models import SellerProfile


class SellerPaymentSettingsForm(forms.ModelForm):
    class Meta:
        model = SellerProfile
        fields = ('bkash_enabled', 'bkash_number', 'nagad_enabled', 'nagad_number')
        widgets = {
            'bkash_number': forms.TextInput(attrs={'class': 'form-control', 'placeholder': '01XXXXXXXXX'}),
            'nagad_number': forms.TextInput(attrs={'class': 'form-control', 'placeholder': '01XXXXXXXXX'}),
            'bkash_enabled': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'nagad_enabled': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

    def clean(self):
        cleaned = super().clean()
        for method in ('bkash', 'nagad'):
            enabled = cleaned.get(f'{method}_enabled')
            number = (cleaned.get(f'{method}_number') or '').strip()
            if enabled and not number:
                self.add_error(f'{method}_number', f'Enter your {method.title()} number or turn this method off.')
            if number and not re.fullmatch(r'01[3-9]\d{8}', number):
                self.add_error(f'{method}_number', 'Enter a valid 11-digit Bangladesh mobile number.')
            cleaned[f'{method}_number'] = number
        return cleaned


class SellerProductForm(forms.ModelForm):
    class Meta:
        model = Product
        fields = (
            'title', 'short_description', 'description', 'category', 'brand', 'version',
            'license_type', 'duration_days', 'price', 'discount_price', 'stock',
            'operating_system', 'image', 'file', 'status', 'is_featured',
        )
        widgets = {
            'description': forms.Textarea(attrs={'rows': 5}),
        }

    def clean(self):
        cleaned_data = super().clean()
        price = cleaned_data.get('price')
        discount_price = cleaned_data.get('discount_price')
        if price is not None and price < 0:
            self.add_error('price', 'Price cannot be negative.')
        if discount_price is not None and discount_price < 0:
            self.add_error('discount_price', 'Discount price cannot be negative.')
        if price is not None and discount_price is not None and discount_price > price:
            self.add_error('discount_price', 'Discount price cannot exceed the regular price.')
        return cleaned_data


class InventoryCatalogProductForm(forms.ModelForm):
    class Meta:
        model = Product
        fields = (
            'title', 'short_description', 'description', 'category', 'brand', 'version',
            'license_type', 'duration_days', 'price', 'discount_price', 'stock',
            'operating_system', 'image', 'file',
        )
        widgets = {'description': forms.Textarea(attrs={'rows': 5})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs['class'] = 'form-select' if isinstance(field.widget, forms.Select) else 'form-control'

    def clean(self):
        cleaned = super().clean()
        price = cleaned.get('price')
        discount = cleaned.get('discount_price')
        if price is not None and price < 0:
            self.add_error('price', 'Price cannot be negative.')
        if discount is not None and discount < 0:
            self.add_error('discount_price', 'Discount price cannot be negative.')
        if price is not None and discount is not None and discount > price:
            self.add_error('discount_price', 'Discount price cannot exceed the regular price.')
        return cleaned


class InventorySoftProductForm(forms.ModelForm):
    license_entry_method = forms.ChoiceField(
        choices=[('manual', 'Enter keys manually'), ('bulk', 'Upload CSV / Excel'), ('automatic', 'Generate secure keys')],
        initial='manual', required=False,
    )
    manual_license_keys = forms.CharField(required=False, widget=forms.Textarea(attrs={'rows': 4, 'placeholder': 'Enter one key per line'}))
    license_upload = forms.FileField(required=False, help_text='Supported: UTF-8 CSV or Excel .xlsx, up to 2 MB.')
    generated_key_count = forms.IntegerField(required=False, min_value=1, max_value=2000, initial=10)
    generated_key_prefix = forms.CharField(required=False, max_length=8, initial='SM')
    generated_key_length = forms.IntegerField(required=False, min_value=16, max_value=64, initial=24)
    license_key_expiry = forms.DateField(required=False, widget=forms.DateInput(attrs={'type': 'date'}))

    class Meta:
        model = SoftProduct
        fields = (
            'title', 'short_description', 'description', 'category', 'price', 'discount_price',
            'version', 'license_type', 'duration_days', 'operating_system', 'image', 'file',
            'requires_license_key', 'license_delivery_method', 'license_validity',
            'license_custom_validity_days', 'license_device_type', 'license_activation_limit', 'license_instructions',
            'softmart_validation_enabled',
        )
        widgets = {
            'description': forms.Textarea(attrs={'rows': 5}),
            'price': forms.NumberInput(attrs={'min': '0', 'step': '0.01'}),
            'discount_price': forms.NumberInput(attrs={'min': '0', 'step': '0.01'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs['class'] = 'form-select' if isinstance(field.widget, forms.Select) else 'form-control'
        for name in ('requires_license_key', 'softmart_validation_enabled'):
            self.fields[name].widget.attrs['class'] = 'form-check-input'
        self.fields['license_instructions'].widget.attrs['rows'] = 3

    def clean(self):
        cleaned = super().clean()
        price = cleaned.get('price')
        discount = cleaned.get('discount_price')
        if price is not None and price < 0:
            self.add_error('price', 'Price cannot be negative.')
        if discount is not None and discount < 0:
            self.add_error('discount_price', 'Discount price cannot be negative.')
        if price is not None and discount is not None and discount > price:
            self.add_error('discount_price', 'Discount price cannot exceed the regular price.')
        if cleaned.get('requires_license_key'):
            method = cleaned.get('license_entry_method') or 'manual'
            confirming_upload = self.data.get('action') == 'confirm_license_upload'
            if method == 'bulk' and not self.files.get('license_upload'):
                self.add_error('license_upload', 'Choose a CSV or .xlsx file to import keys.')
            if method == 'automatic' and not cleaned.get('generated_key_count'):
                self.add_error('generated_key_count', 'Choose how many keys to generate.')
            if method == 'automatic' and not cleaned.get('softmart_validation_enabled'):
                self.add_error('softmart_validation_enabled', 'SoftMart-generated keys require the SoftMart validation API to be enabled.')
            if cleaned.get('license_validity') == 'custom' and not cleaned.get('license_custom_validity_days'):
                self.add_error('license_custom_validity_days', 'Enter the custom validity in days.')
            if cleaned.get('license_key_expiry') and cleaned['license_key_expiry'] < timezone.localdate():
                self.add_error('license_key_expiry', 'Key expiry date cannot be in the past.')
        return cleaned


ProductFeatureFormSet = inlineformset_factory(
    Product,
    ProductFeature,
    fields=('text',),
    extra=3,
    can_delete=True,
    widgets={'text': forms.TextInput(attrs={'placeholder': 'e.g. Lifetime license, Windows 10/11 support'})},
)
