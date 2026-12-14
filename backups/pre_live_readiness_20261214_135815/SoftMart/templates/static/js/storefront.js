document.addEventListener('DOMContentLoaded', function () {
  const menuButton = document.getElementById('menuToggle');
  const navigation = document.getElementById('mainNav');
  if (menuButton && navigation) {
    menuButton.addEventListener('click', function () {
      const open = navigation.classList.toggle('open');
      menuButton.setAttribute('aria-expanded', String(open));
    });
    navigation.querySelectorAll('a').forEach(function (link) {
      link.addEventListener('click', function () {
        navigation.classList.remove('open');
        menuButton.setAttribute('aria-expanded', 'false');
      });
    });
  }

});
