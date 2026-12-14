from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import UserCreationForm
from django.utils.text import slugify

from .phone_utils import normalize_bd_mobile
from .models import UserProfile
from sellers.models import SellerProfile

User = get_user_model()


class RegistrationForm(UserCreationForm):
    email = forms.EmailField(required=True)
    full_name = forms.CharField(max_length=120, required=True)
    phone_number = forms.CharField(max_length=20, required=True)
    role = forms.ChoiceField(
        choices=[
            (User.ROLE_CUSTOMER, 'Customer'),
            (User.ROLE_SELLER, 'Seller'),
        ],
        initial=User.ROLE_CUSTOMER,
        required=True,
        label='Account type',
    )

    class Meta:
        model = User
        fields = ('full_name', 'email', 'phone_number', 'role', 'password1', 'password2')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['password1'].help_text = ''
        self.fields['password2'].help_text = ''

    def clean_email(self):
        email = self.cleaned_data.get('email')
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError('A user with this email already exists.')
        return email

    def clean_phone_number(self):
        phone = self.cleaned_data.get('phone_number')
        if User.objects.filter(phone_number=phone).exists():
            raise forms.ValidationError('A user with this phone number already exists.')
        return phone

    def save(self, commit=True):
        user = super().save(commit=False)
        user.email = self.cleaned_data['email']
        user.full_name = self.cleaned_data['full_name']
        user.phone_number = self.cleaned_data['phone_number']
        user.role = self.cleaned_data['role']
        if user.role == User.ROLE_SELLER:
            user.account_status = 'pending'
            user.is_active = False
        base_username = slugify(self.cleaned_data['email'].split('@')[0]) or 'user'
        base_username = base_username[:140]
        username = base_username
        suffix = 1
        while User.objects.filter(username=username).exists():
            suffix += 1
            username = f'{base_username[:150 - len(str(suffix)) - 1]}-{suffix}'
        user.username = username
        if commit:
            user.save()
        return user


class ProfileForm(forms.ModelForm):
    full_name = forms.CharField(max_length=120, required=False)
    phone_number = forms.CharField(max_length=20, required=False)
    bkash_number = forms.CharField(max_length=20, required=False)
    business_name = forms.CharField(max_length=150, required=False)
    store_name = forms.CharField(max_length=150, required=False)
    description = forms.CharField(required=False, widget=forms.Textarea(attrs={'rows': 3}))

    class Meta:
        model = UserProfile
        fields = ('address', 'city', 'country', 'postal_code', 'bio')
        widgets = {'bio': forms.Textarea(attrs={'rows': 3})}

    def __init__(self, *args, user=None, seller_profile=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.seller_profile = seller_profile
        if user:
            self.fields['full_name'].initial = user.full_name
            self.fields['phone_number'].initial = user.phone_number
            if user.role == User.ROLE_SELLER:
                self.fields['bkash_number'].initial = seller_profile.bkash_number if seller_profile else ''
                self.fields['bkash_number'].label = 'bKash Receiving Number'
                self.fields['bkash_number'].help_text = 'Customers will send payments for your products to this bKash number.'
                self.fields['business_name'].initial = seller_profile.business_name if seller_profile else ''
                self.fields['store_name'].initial = seller_profile.store_name if seller_profile else ''
                self.fields['description'].initial = seller_profile.description if seller_profile else ''
            else:
                self.fields['phone_number'].label = 'Phone Number'

    def clean_phone_number(self):
        phone = self.cleaned_data.get('phone_number')
        if phone:
            phone = phone.strip()
        if phone and User.objects.filter(phone_number=phone).exclude(pk=self.user.pk).exists():
            raise forms.ValidationError('A user with this phone number already exists.')
        return phone

    def clean_bkash_number(self):
        value = self.cleaned_data.get('bkash_number', '')
        if self.user and self.user.role == User.ROLE_SELLER and value:
            normalized = normalize_bd_mobile(value)
            if not normalized:
                raise forms.ValidationError('Enter a valid Bangladesh bKash number, such as 01XXXXXXXXX or +8801XXXXXXXXX.')
            return normalized
        return value.strip()

    def save(self, commit=True):
        profile = super().save(commit=False)
        if self.user:
            self.user.full_name = self.cleaned_data['full_name']
            self.user.phone_number = self.cleaned_data['phone_number'] or None
            self.user.save(update_fields=['full_name', 'phone_number'])
            if self.user.role == User.ROLE_SELLER and self.seller_profile:
                self.seller_profile.bkash_number = self.cleaned_data.get('bkash_number', '')
                self.seller_profile.business_name = self.cleaned_data['business_name'].strip() or self.seller_profile.business_name
                self.seller_profile.store_name = self.cleaned_data['store_name'].strip() or self.seller_profile.store_name
                self.seller_profile.description = self.cleaned_data['description'].strip()
                self.seller_profile.save(update_fields=['bkash_number', 'business_name', 'store_name', 'description'])
        if commit:
            profile.save()
        return profile


class AvatarForm(forms.ModelForm):
    class Meta:
        model = User
        fields = ('avatar',)
