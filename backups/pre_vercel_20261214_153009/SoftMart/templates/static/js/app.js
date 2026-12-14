document.addEventListener('DOMContentLoaded', function () {

  // ── OTP inputs ──
  const otpInputs = document.querySelectorAll('.otp-inputs input');
  if (otpInputs.length) {
    otpInputs.forEach((input, index) => {
      input.addEventListener('input', function () {
        if (this.value.length > 1) this.value = this.value.slice(0, 1);
        if (this.value && index < otpInputs.length - 1) otpInputs[index + 1].focus();
      });
      input.addEventListener('keydown', function (event) {
        if (event.key === 'Backspace' && !this.value && index > 0) otpInputs[index - 1].focus();
      });
    });
  }

});
