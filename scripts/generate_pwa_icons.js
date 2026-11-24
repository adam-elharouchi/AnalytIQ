const { chromium } = require('playwright');

/* An installed icon is not a favicon scaled up.
 *
 *  - "any" fills the square: the launcher draws it as-is, so it needs its
 *    own background or it sits transparent on whatever the wallpaper is.
 *  - "maskable" is cropped to whatever shape the platform likes — a circle
 *    on most Android launchers — so everything that matters has to live
 *    inside the middle 80%, the "safe zone". Shipping one icon for both
 *    roles is how you get a logo with its edges shaved off.
 */
function svg(size, maskable) {
  const bg = '#111827';           // --bg-primary
  const fg = '#4f7ef7';           // the favicon's blue
  // Maskable: keep the glyph inside the safe zone, so a circular crop
  // cannot clip it. "any": fill more of the square.
  const scale = maskable ? 0.42 : 0.58;
  const fontSize = Math.round(size * scale);
  const radius = maskable ? 0 : Math.round(size * 0.22);
  return `<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 ${size} ${size}">
    <rect width="${size}" height="${size}" rx="${radius}" fill="${bg}"/>
    <text x="50%" y="50%" dy="0.35em" text-anchor="middle"
          font-family="'Segoe UI', Arial, sans-serif" font-weight="700"
          font-size="${fontSize}" fill="${fg}" letter-spacing="-${Math.round(size * 0.02)}">IQ</text>
  </svg>`;
}

(async () => {
  const b = await chromium.launch();
  const specs = [
    [192, false, 'static/icons/icon-192.png'],
    [512, false, 'static/icons/icon-512.png'],
    [192, true, 'static/icons/icon-192-maskable.png'],
    [512, true, 'static/icons/icon-512-maskable.png'],
    [180, false, 'static/icons/apple-touch-icon.png'],
  ];
  for (const [size, maskable, out] of specs) {
    const p = await b.newPage({ viewport: { width: size, height: size },
                                deviceScaleFactor: 1 });
    await p.setContent(`<body style="margin:0">${svg(size, maskable)}</body>`);
    await p.screenshot({ path: out, omitBackground: false });
    await p.close();
    console.log('  wrote', out, `${size}x${size}`, maskable ? '(maskable)' : '');
  }
  await b.close();
})();
