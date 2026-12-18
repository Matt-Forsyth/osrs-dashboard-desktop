'use strict';
(() => {
  const button = document.querySelector('#profile-picture');
  const picker = document.querySelector('#profile-picture-file');
  const status = document.querySelector('#profile-picture-status');
  const image = button.querySelector('img');
  const defaultImage = image.getAttribute('src');
  let linked = false, saving = false, revision = '';

  function paint(value) {
    if (typeof value !== 'string' || !/^\d{1,20}$/.test(value) || (revision && BigInt(value) <= BigInt(revision))) return;
    revision = value;
    image.src = `/api/avatar?revision=${encodeURIComponent(value)}`;
  }
  image.addEventListener('error', () => {
    if (image.getAttribute('src') !== defaultImage) image.src = defaultImage;
  });
  window.syncProfilePicture = (name, value) => {
    linked = !!name;
    button.disabled = !linked || saving;
    if (!saving && linked) paint(value);
  };
  button.addEventListener('click', () => picker.click());
  picker.addEventListener('change', async () => {
    const picture = picker.files[0];
    picker.value = '';
    if (!picture || !linked || saving) return;
    saving = true;
    button.disabled = true;
    status.textContent = 'Saving profile picture…';
    let decoded;
    try {
      if (!['image/png','image/jpeg','image/webp'].includes(picture.type) || picture.size > 12*1024*1024) {
        throw new Error('Choose a PNG, JPEG, or WebP under 12 MB.');
      }
      globalThis.checkAvatarImage(await picture.arrayBuffer(), picture.type);
      decoded = await createImageBitmap(picture);
      if (!decoded.width || !decoded.height || decoded.width*decoded.height > 32_000_000) throw new Error('Choose a smaller image.');
      const canvas = document.createElement('canvas');
      canvas.width = canvas.height = 192;
      const side = Math.min(decoded.width, decoded.height);
      canvas.getContext('2d').drawImage(decoded, (decoded.width-side)/2, (decoded.height-side)/2, side, side, 0, 0, 192, 192);
      const png = canvas.toDataURL('image/png').split(',')[1];
      const result = await fetch('/api/avatar', {method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({png}), signal:AbortSignal.timeout(10000)});
      const answer = await result.json();
      if (!result.ok || !answer.revision) throw new Error(answer.error || 'Could not save your profile picture.');
      paint(answer.revision);
      status.textContent = 'Profile picture saved on this device.';
    } catch (error) {
      status.textContent = error instanceof Error ? `Picture not saved. ${error.message}` : 'Picture not saved.';
    } finally {
      decoded?.close();
      saving = false;
      button.disabled = !linked;
    }
  });
})();
