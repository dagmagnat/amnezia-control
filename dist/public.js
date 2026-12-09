"use strict";

(() => {
  const dialog = document.querySelector('#loginDialog');
  const form = document.querySelector('#publicLoginForm');
  const error = document.querySelector('#loginError');
  const submit = document.querySelector('#submitLogin');
  const openLogin = document.querySelector('#openLogin');
  const closeLogin = document.querySelector('#closeLogin');
  const languageToggle = document.querySelector('#languageToggle');
  const nav = document.querySelector('.site-header nav');
  const labels = [...document.querySelectorAll('[data-i18n]')];

  const ru = Object.fromEntries(labels.map(label => [label.dataset.i18n, label.textContent]));
  const en = {
    nav: 'How it works',
    signIn: 'Sign in',
    titleOne: 'How the',
    titleTwo: 'internet works',
    intro: 'What happens when you open a website? Follow a request from your browser to the server and back.',
    explore: 'Explore the basics',
    mapTitle: 'A request’s journey',
    device: 'Browser',
    network: 'Network',
    server: 'Server',
    response: 'Server response',
    basicsTitle: 'What happens along the way',
    dnsTitle: 'The browser finds the address',
    dnsText: 'You enter a website’s name. DNS helps the browser find the IP address that should receive the request.',
    routeTitle: 'The network delivers the packets',
    routeText: 'The request travels in small packets. Routers pass them between networks until they reach the destination.',
    webTitle: 'The server responds',
    webText: 'Your browser receives the page. HTTPS encrypts the exchange and helps verify the website’s identity.',
    toTop: 'Back to top ↑',
    loginTitle: 'Sign in to your account',
    username: 'Username',
    password: 'Password',
    continue: 'Sign in'
  };

  let lang = 'ru';
  try {
    if (localStorage.getItem('ac-language') === 'en') lang = 'en';
  } catch (_) {}

  function translate() {
    document.documentElement.lang = lang;
    document.title = lang === 'ru' ? 'Atlas — как устроен интернет' : 'Atlas — how the internet works';
    const copy = lang === 'ru' ? ru : en;
    labels.forEach(label => { label.textContent = copy[label.dataset.i18n]; });
    languageToggle.textContent = lang === 'ru' ? 'EN' : 'RU';
    languageToggle.setAttribute('aria-label', lang === 'ru' ? 'Switch to English' : 'Переключить на русский');
    closeLogin.setAttribute('aria-label', lang === 'ru' ? 'Закрыть' : 'Close');
    nav.setAttribute('aria-label', lang === 'ru' ? 'Навигация' : 'Navigation');
  }

  languageToggle.addEventListener('click', () => {
    lang = lang === 'ru' ? 'en' : 'ru';
    try { localStorage.setItem('ac-language', lang); } catch (_) {}
    error.textContent = '';
    translate();
  });
  openLogin.addEventListener('click', () => dialog.showModal());
  closeLogin.addEventListener('click', () => dialog.close());
  dialog.addEventListener('close', () => {
    form.elements.password.value = '';
    error.textContent = '';
  });
  dialog.addEventListener('click', event => {
    if (event.target !== dialog) return;
    const { left, right, top, bottom } = dialog.getBoundingClientRect();
    if (event.clientX < left || event.clientX > right || event.clientY < top || event.clientY > bottom) dialog.close();
  });

  async function json(url, options) {
    const response = await fetch(url, { ...options, credentials: 'same-origin', cache: 'no-store' });
    if (!response.ok) {
      const error = new Error();
      error.status = response.status;
      throw error;
    }
    return response.json();
  }

  const loginErrors = {
    ru: {
      401: 'Неверный логин или пароль.',
      429: 'Слишком много попыток. Повторите через 5 минут.',
      default: 'Не удалось войти. Проверьте соединение и повторите.'
    },
    en: {
      401: 'Invalid username or password.',
      429: 'Too many attempts. Try again in 5 minutes.',
      default: 'Unable to sign in. Check your connection and try again.'
    }
  };

  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (submit.disabled) return;
    submit.disabled = true;
    error.textContent = '';
    submit.textContent = lang === 'ru' ? 'Проверяем…' : 'Signing in…';
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 15000);
    try {
      const me = await json('/api/me', { signal: controller.signal });
      await json('/api/login', {
        method: 'POST',
        signal: controller.signal,
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': me.csrf },
        body: JSON.stringify({ username: form.elements.username.value, password: form.elements.password.value })
      });
      form.elements.password.value = '';
      window.location.replace('/');
    } catch (failure) {
      const messages = loginErrors[lang];
      error.textContent = messages[failure.status] || messages.default;
      form.elements.password.value = '';
      form.elements.password.focus();
    } finally {
      clearTimeout(timer);
      submit.disabled = false;
      submit.textContent = (lang === 'ru' ? ru : en).continue;
    }
  });

  translate();
})();
