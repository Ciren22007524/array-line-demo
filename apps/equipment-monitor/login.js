'use strict';
document.getElementById('login-error').hidden = !new URLSearchParams(location.search).has('error');
