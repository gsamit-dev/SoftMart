from django import forms
from django.forms import inlineformset_factory

from .models import SoftProduct, SoftProductFeature, SoftProductReview


class SoftProductReviewForm(forms.ModelForm):
    rating = forms.ChoiceField(choices=[(value, f'{value} Star') for value in range(1, 6)])
    comment = forms.CharField(required=False, max_length=3000, widget=forms.Textarea(attrs={'rows': 3}))

    class Meta:
        model = SoftProductReview
        fields = ('rating', 'comment')


class SoftProductForm(forms.ModelForm):
    class Meta:
        model = SoftProduct
        fields = (
            'title', 'short_description', 'description',
            'category', 'price', 'discount_price',
            'version', 'license_type', 'duration_days', 'operating_system',
            'image', 'file', 'status',
        )
        widgets = {
            'description': forms.Textarea(attrs={'rows': 5, 'placeholder': 'Full product description...'}),
            'short_description': forms.TextInput(attrs={'placeholder': 'Brief one-line description'}),
            'price': forms.NumberInput(attrs={'min': '0', 'step': '0.01', 'placeholder': '0.00'}),
            'discount_price': forms.NumberInput(attrs={'min': '0', 'step': '0.01', 'placeholder': '0.00 (optional)'}),
            'version': forms.TextInput(attrs={'placeholder': 'e.g. 2.1.0'}),
            'license_type': forms.TextInput(attrs={'placeholder': 'e.g. Lifetime, 1 Year, Per Device'}),
            'duration_days': forms.NumberInput(attrs={'min': '1', 'placeholder': '365'}),
        }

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


SoftProductFeatureFormSet = inlineformset_factory(
    SoftProduct,
    SoftProductFeature,
    fields=('text',),
    extra=3,
    can_delete=True,
    widgets={
        'text': forms.TextInput(attrs={'placeholder': 'e.g. Works on Windows 10/11, Lifetime license'}),
    },
)
