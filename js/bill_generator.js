/**
 * Canvas-based bill image generator.
 * Draws a Bitcoin address and its key, as text and as QR codes, on the picture of a bill.
 *
 * Zero external dependencies (uses qr_generator.js for QR codes).
 */

const BILL_WIDTH = 1843;
const BILL_HEIGHT = 784;

// Fallback sweep page URL for bill QR codes (used when window.location is
// not available, e.g. Node.js / test environments).  When running in a
// browser, the QR always uses window.location so it matches the current host.
const SWEEP_PAGE_URL = 'https://byteapps.com/bitcoin-gift-paper-wallet/sweep.html';

// Printed on a SegWit bill with a separate backup key: where to collect the coins.
// It must keep opening the sweep page for as long as such bills exist.
// It is fixed text, as a bill must not name where it happened to be made.
const SEGWIT_BACKUP_ADDRESS = 'collect.byteapps.com';


// ============================================================
// Designs
// ============================================================

// The pictures hold the titles, the labels and the light plates; the code adds only what differs per bill.
const DESIGNS = [
    { id: 'genesis', name: 'Genesis note', picture: 'assets/bills/genesis.png' },
    { id: 'cypherpunk', name: 'Cypherpunk banknote', picture: 'assets/bills/cypherpunk.png' },
    { id: 'terminal', name: 'Terminal', picture: 'assets/bills/terminal.png' },
];
const DEFAULT_DESIGN = 'genesis';

const MONO_FONT = '"Courier New", monospace';
const SANS_FONT = 'Arial, Helvetica, sans-serif';
const NARROW_FONT = '"Arial Narrow", "Helvetica Neue", Arial, sans-serif';

// Light modules around each code inside its box. The plates reach a little further than the boxes,
// so at least 4 modules of the densest code are light.
const QUIET_MODULES = 3;
const CODE_COLOR = 'black';

// Where everything goes, in pixels of the bill; 27 px is about 6.5 pt when it is printed 156 mm wide.
// No plate is painted under a code or a text: those of the picture are light, some with cut corners.
// tweakedRight: right edge of the "(tweaked)" label below the key's code, clear of a cut corner.
// backupKeys and backupAddress are only on a SegWit bill with a separate backup key.
const LAYOUTS = {
    genesis: {
        addressQr: { x1: 91, y1: 201, x2: 385, y2: 495 },
        privkeyQr: { x1: 1458, y1: 201, x2: 1752, y2: 495, tweakedRight: 1752 },
        addressText: { x1: 98, y1: 670, x2: 880, y2: 710, color: '#0c3033', align: 'center' },
        keyText: { x1: 1056, y1: 86, x2: 1750, y2: 128, color: '#7a2e00', align: 'center' },
        timestamp: { right: 1440, baseline: 704, size: 14, color: '#0c3033' },
        backupKeys: { x: 1696, y: 532, scale: 0.6, colors: ['#f0a040', '#fffdf6'], outlineColor: '#0c3033' },
        backupAddress: { x1: 1455, x2: 1755, baseline: 607, size: 27, color: '#0c3033', fontFamily: SANS_FONT },
    },
    cypherpunk: {
        addressQr: { x1: 64, y1: 214, x2: 348, y2: 498 },
        privkeyQr: { x1: 1481, y1: 200, x2: 1779, y2: 498, tweakedRight: 1762 },
        addressText: { x1: 80, y1: 674, x2: 886, y2: 720, color: '#1b0f26', align: 'center' },
        keyText: { x1: 957, y1: 674, x2: 1763, y2: 720, color: '#1b0f26', align: 'center' },
        timestamp: { right: 1779, baseline: 752, size: 14, color: '#ffe2b8' },
        backupKeys: { x: 1727, y: 539, scale: 0.65, colors: ['#ffc76a', '#fff3df'], outlineColor: '#120a1c' },
        backupAddress: { x1: 1481, x2: 1779, baseline: 616, size: 27, color: '#fff3df', fontFamily: SANS_FONT },
    },
    terminal: {
        addressQr: { x1: 44, y1: 184, x2: 344, y2: 484 },
        privkeyQr: { x1: 1499, y1: 184, x2: 1799, y2: 484, tweakedRight: 1796 },
        addressText: { x1: 246, y1: 665, x2: 1068, y2: 705, color: '#04140a', align: 'left' },
        keyText: { x1: 977, y1: 723, x2: 1785, y2: 763, color: '#04140a', align: 'left' },
        timestamp: { right: 1802, baseline: 692, size: 16, color: '#3aa85c' },
        backupKeys: { x: 1732, y: 527, scale: 0.7, colors: ['#ffc23c', '#eaffe6'], outlineColor: '#050d08' },
        backupAddress: { x1: 1499, x2: 1799, baseline: 608, size: 27, color: '#eaffe6', fontFamily: MONO_FONT },
    },
};

// The two overlapping keys of a SegWit bill with a separate backup key. The sweep page draws the same
// keys, and README names them. Each lies along x, bow to the left, its bow centred on (bow.x, 0);
// dx, dy and angle place it, the second one over the first.
const KEY_SHAPE = {
    outline: 5,
    bow: { x: -30, radius: 20, hole: 8 },
    shank: 6,  // half its height
    blade: [[50, -6], [50, 16], [41, 16], [41, 6], [33, 6], [33, 13], [24, 13], [24, 6]],
    pair: [{ dx: 7, dy: -11, angle: -0.32 }, { dx: -5, dy: 12, angle: 0.12 }],
};

/** The design with this id; anything else is an error. */
function _designById(id) {
    const design = DESIGNS.find(d => d.id === id);
    if (!design) throw new Error(`Unknown design. There are: ${DESIGNS.map(d => d.id).join(', ')}.`);
    return design;
}


// ============================================================
// Font helpers
// ============================================================

/**
 * Find the largest font size (descending from startSize) where text fits
 * within the given width and height constraints.
 *
 * @param {CanvasRenderingContext2D} ctx
 * @param {string} text
 * @param {number} maxWidth
 * @param {number} maxHeight
 * @param {number} startSize
 * @param {string} fontFamily
 * @param {string} [style] - e.g. "bold", so that the text is measured as it is drawn
 * @returns {{ font: string, width: number, height: number, size: number }}
 */
function _fitFontToBox(ctx, text, maxWidth, maxHeight, startSize, fontFamily, style) {
    if (startSize === undefined) startSize = 36;
    if (fontFamily === undefined) fontFamily = MONO_FONT;

    for (let size = startSize; size > 5; size--) {
        const font = `${style || ''} ${size}px ${fontFamily}`.trim();
        ctx.font = font;
        const metrics = ctx.measureText(text);
        const tw = metrics.width;
        // Approximate text height from font size (Canvas doesn't have reliable height metrics)
        const th = size * 1.2;
        if (tw <= maxWidth && th <= maxHeight) {
            return { font, width: tw, height: th, size };
        }
    }
    const font = `${style || ''} 6px ${fontFamily}`.trim();
    ctx.font = font;
    const metrics = ctx.measureText(text);
    return { font, width: metrics.width, height: 6 * 1.2, size: 6 };
}


// ============================================================
// Parts of a bill
// ============================================================

/** Draw a QR code in the middle of a box; returns the height of the light zone around it. */
function _drawCode(ctx, text, { x1, y1, x2, y2 }) {
    const matrix = QRGenerator.generateQR(text, QRGenerator.EC_M);
    const side = Math.min(x2 - x1, y2 - y1);
    const moduleSize = side / (matrix.length + 2 * QUIET_MODULES);
    QRGenerator.qrToCanvas(matrix, ctx, x1 + Math.floor((x2 - x1 - side) / 2), y1 + Math.floor((y2 - y1 - side) / 2),
        moduleSize, QUIET_MODULES, CODE_COLOR, 'transparent');
    return QUIET_MODULES * moduleSize;
}

/**
 * Draw a line of text as large as its box allows, with an optional small suffix right after it.
 *
 * @param {Object} box - x1, y1, x2, y2, color and align ("left" or "center")
 * @param {{ fontFamily: string, style: string, margin: number, suffix: string }} look
 */
function _drawLine(ctx, text, box, { fontFamily, style = '', margin = 0, suffix = '' }) {
    const { x1, y1, x2, y2, color, align } = box;
    const suffixFont = `12px ${SANS_FONT}`;
    ctx.font = suffixFont;
    const suffixWidth = suffix ? ctx.measureText(suffix).width + 2 : 0;
    const height = y2 - y1;
    const fit = _fitFontToBox(ctx, text, x2 - x1 - 2 * margin - suffixWidth, height, 36, fontFamily, style);
    const x = align === 'left' ? x1 : x1 + (x2 - x1 - fit.width - suffixWidth) / 2;

    ctx.fillStyle = color;
    ctx.font = fit.font;
    ctx.fillText(text, x, y1 + (height + fit.size * 0.7) / 2);
    if (suffix) {
        ctx.font = suffixFont;
        ctx.fillText(suffix, x + fit.width + 2, y1 + (height + 12 * 0.7) / 2);
    }
}

function _drawBackupKeys(ctx, { x, y, scale, colors, outlineColor }) {
    const { outline, bow, shank, blade, pair } = KEY_SHAPE;
    const a = Math.asin(shank / bow.radius);  // where the shank leaves the bow
    const join = bow.x + bow.radius * Math.cos(a);
    pair.forEach(({ dx, dy, angle }, i) => {
        ctx.save();
        ctx.translate(x + dx * scale, y + dy * scale);
        ctx.rotate(angle);
        ctx.scale(scale, scale);
        ctx.beginPath();
        ctx.moveTo(join, -shank);
        blade.forEach(([u, v]) => ctx.lineTo(u, v));
        ctx.lineTo(join, shank);
        ctx.arc(bow.x, 0, bow.radius, a, 2 * Math.PI - a);
        ctx.closePath();
        // The hole, drawn the other way round so that it stays empty
        ctx.moveTo(bow.x + bow.hole, 0);
        ctx.arc(bow.x, 0, bow.hole, 2 * Math.PI, 0, true);
        ctx.closePath();
        // Half of the line is under the fill
        ctx.lineJoin = 'round';
        ctx.lineWidth = 2 * outline;
        ctx.strokeStyle = outlineColor;
        ctx.stroke();
        ctx.fillStyle = colors[i];
        ctx.fill();
        ctx.restore();
    });
}


// ============================================================
// QR code content
// ============================================================

/**
 * Text for the address QR code. A bech32 address means the same in capitals,
 * and its QR code is then smaller. Anything else is case-sensitive.
 */
function _addressQrText(address) {
    return /^(bc1|tb1|bcrt1)[0-9a-z]+$/.test(address) ? address.toUpperCase() : address;
}


// ============================================================
// Main generator
// ============================================================

/**
 * Generate a bill image on an HTML5 Canvas.
 *
 * @param {HTMLCanvasElement} canvas - Target canvas element
 * @param {HTMLImageElement} templateImg - Pre-loaded picture of the same design
 * @param {string} address - Bitcoin address (bc1q... or bc1p...)
 * @param {string} privateKeyWif - WIF-encoded private key
 * @param {string} addressType - "segwit", "taproot" or "segwit_backup"
 * @param {boolean} isTweaked - If true, add "(tweaked)" labels
 * @param {string} network - "mainnet", "testnet4", or "regtest"
 * @param {string} [design] - id of one of DESIGNS; an unknown one throws before anything is drawn
 */
function generateBillOnCanvas(canvas, templateImg, address, privateKeyWif, addressType, isTweaked, network, design) {
    if (addressType === undefined) addressType = 'taproot';
    if (isTweaked === undefined) isTweaked = false;
    if (network === undefined) network = 'mainnet';
    if (design === undefined) design = DEFAULT_DESIGN;
    const layout = LAYOUTS[_designById(design).id];

    canvas.width = BILL_WIDTH;
    canvas.height = BILL_HEIGHT;
    const ctx = canvas.getContext('2d');
    // Each letter by itself: some fonts join them, and then show the 8x7 in an address as 8\u00d77
    ctx.textRendering = 'optimizeSpeed';
    ctx.drawImage(templateImg, 0, 0, BILL_WIDTH, BILL_HEIGHT);

    // The key's code is a sweep URL (with WIF, network and type), so scanning it
    // opens the sweep page with the fields filled in.
    _drawCode(ctx, _addressQrText(address), layout.addressQr);
    const quiet = _drawCode(ctx, buildSweepQrContent(privateKeyWif, network, addressType, isTweaked), layout.privkeyQr);

    // Below that code, in its light zone and never over a module
    if (isTweaked) {
        const label = '(tweaked)';
        const { x1, y2, tweakedRight } = layout.privkeyQr;
        const fit = _fitFontToBox(ctx, label, tweakedRight - x1, quiet, 12, SANS_FONT);
        ctx.font = fit.font;
        ctx.fillStyle = CODE_COLOR;
        ctx.fillText(label, tweakedRight - fit.width, y2 - fit.size * 0.3);
    }

    if (addressType === 'segwit_backup') {
        _drawBackupKeys(ctx, layout.backupKeys);
        const { x1, x2, baseline, size, color, fontFamily } = layout.backupAddress;
        ctx.font = _fitFontToBox(ctx, SEGWIT_BACKUP_ADDRESS, x2 - x1, Infinity, size, fontFamily, 'bold').font;
        ctx.fillStyle = color;
        ctx.fillText(SEGWIT_BACKUP_ADDRESS, x1, baseline);
    }

    _drawLine(ctx, privateKeyWif, layout.keyText,
        { fontFamily: MONO_FONT, style: 'bold', suffix: isTweaked ? ' (tweaked)' : '' });

    // The longer addresses, of 62 characters and more, in a narrow font
    const isLong = addressType === 'taproot' || addressType === 'segwit_backup';
    _drawLine(ctx, address, layout.addressText, { fontFamily: isLong ? NARROW_FONT : MONO_FONT, margin: 12 });

    // When the bill was made, as "2027-01-02 03:04:05 UTC"
    const { right, baseline, size, color } = layout.timestamp;
    const timestamp = new Date().toISOString().slice(0, 19).replace('T', ' ') + ' UTC';
    ctx.font = `${size}px ${MONO_FONT}`;
    ctx.fillStyle = color;
    ctx.fillText(timestamp, right - ctx.measureText(timestamp).width, baseline);
}

/**
 * Build the sweep-page URL embedded in the private-key QR code.
 *
 * The WIF is placed in the URL fragment so it is never sent to the server
 * in request lines or access logs. Callers must not switch this back to a
 * query string.
 *
 * @param {string} privateKeyWif
 * @param {string} network
 * @param {string} addressType
 * @param {boolean} isTweaked
 * @param {string} [sweepBase] - Override base URL (tests / non-browser)
 * @returns {string}
 */
function buildSweepQrContent(privateKeyWif, network, addressType, isTweaked, sweepBase) {
    // Use the current host so the QR works whether the site is served
    // from the published Pages site, a local Python server, or any other origin.
    // Falls back to the published site URL when window.location is unavailable.
    if (!sweepBase) {
        if (typeof window !== 'undefined' && window.location) {
            sweepBase = new URL('sweep.html', window.location.href).href;
        } else {
            sweepBase = SWEEP_PAGE_URL;
        }
    }
    const params = new URLSearchParams();
    params.set('wif', privateKeyWif);
    params.set('network', network || 'mainnet');
    let sweepType = addressType || 'taproot';
    if (addressType === 'taproot' && isTweaked) sweepType = 'taproot_tweaked';
    params.set('type', sweepType);
    return sweepBase + '#' + params.toString();
}

/**
 * Generate a bill and return it as a data URL (PNG).
 *
 * @param {HTMLImageElement} templateImg - Pre-loaded picture of the same design
 * @param {string} address - Bitcoin address
 * @param {string} privateKeyWif - WIF-encoded private key
 * @param {string} addressType - "segwit", "taproot" or "segwit_backup"
 * @param {boolean} isTweaked - If true, add "(tweaked)" labels
 * @param {string} network - "mainnet", "testnet4", or "regtest"
 * @param {string} [design] - id of one of DESIGNS; an unknown one throws before anything is drawn
 * @returns {string} Data URL of the bill image (PNG)
 */
function generateBillDataURL(templateImg, address, privateKeyWif, addressType, isTweaked, network, design) {
    const canvas = document.createElement('canvas');
    generateBillOnCanvas(canvas, templateImg, address, privateKeyWif, addressType, isTweaked, network, design);
    return canvas.toDataURL('image/png');
}

/**
 * Pre-load the picture of a design.
 *
 * @param {string} [templatePath] - its "picture" in DESIGNS; without it, that of the default design
 * @returns {Promise<HTMLImageElement>} Loaded image element
 */
function loadBillTemplate(templatePath) {
    if (templatePath === undefined) templatePath = _designById(DEFAULT_DESIGN).picture;
    return new Promise((resolve, reject) => {
        const img = new Image();
        img.onload = () => resolve(img);
        img.onerror = () => reject(new Error('Failed to load bill template: ' + templatePath));
        img.src = templatePath;
    });
}


// ============================================================
// Exports
// ============================================================

const BillGenerator = {
    generateBillOnCanvas,
    generateBillDataURL,
    loadBillTemplate,
    buildSweepQrContent,
    DESIGNS,
    DEFAULT_DESIGN,
    LAYOUTS,
    SEGWIT_BACKUP_ADDRESS,
    BILL_WIDTH,
    BILL_HEIGHT,
    SWEEP_PAGE_URL,
};

if (typeof window !== 'undefined') {
    window.BillGenerator = BillGenerator;
}

if (typeof module !== 'undefined' && module.exports) {
    module.exports = BillGenerator;
}
