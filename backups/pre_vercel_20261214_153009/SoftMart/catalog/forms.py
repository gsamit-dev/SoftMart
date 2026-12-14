from django import forms

from orders.models import Review


class ReviewForm(forms.ModelForm):
    comment = forms.CharField(required=False, max_length=3000, widget=forms.Textarea(attrs={'rows': 3, 'placeholder': 'Share your experience'}))

    class Meta:
        model = Review
        fields = ('rating', 'comment')
        widgets = {
            'rating': forms.Select(choices=[(number, f'{number} Star') for number in range(1, 6)]),
            'comment': forms.Textarea(attrs={'rows': 3, 'placeholder': 'Share your experience'}),
        }
