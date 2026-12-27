/**
 * ══════════════════════════════════════════════════════════════════════
 * EasyPharma - Purchase Entry Modular Engine
 * Architecture: Clean JS Module with DRY Utilities & Defensive State Management
 * ══════════════════════════════════════════════════════════════════════
 */

// Global Application State
window.items = [];
window.selectedProduct = null;
window.currentBatchHistory = [];
window._autoFilledBatchKey = null;
window.searchSelectedIndex = -1;
window.batchSelectedIndex = -1;
window.availableCreditNotes = [];
window.pendingCsvData = null;
window.pendingMissingProducts = [];
window.__isPurchaseSubmitting = false;
window.__purchaseManualRoundOff = false;

function parsePurchaseDateParts(value) {
    if (!value) return null;
    const text = String(value).trim();
    if (!text) return null;

    let year, month, day;
    const isoMatch = text.match(/^(\d{4})-(\d{1,2})-(\d{1,2})(?:[T\s].*)?$/);
    if (isoMatch) {
        year = Number(isoMatch[1]);
        month = Number(isoMatch[2]);
        day = Number(isoMatch[3]);
    } else {
        const cleaned = text.replace(/[\/.\s_]+/g, '-');
        const sepMatch = cleaned.match(/^(\d{1,2})-(\d{1,2})-(\d{2}|\d{4})$/);
        if (sepMatch) {
            day = Number(sepMatch[1]);
            month = Number(sepMatch[2]);
            let yNum = Number(sepMatch[3]);
            if (sepMatch[3].length === 2) {
                yNum = Math.floor(new Date().getFullYear() / 100) * 100 + yNum;
            }
            year = yNum;
        } else {
            const digits = cleaned.replace(/\D/g, '');
            if (digits.length === 6) {
                day = Number(digits.slice(0, 2));
                month = Number(digits.slice(2, 4));
                year = Math.floor(new Date().getFullYear() / 100) * 100 + Number(digits.slice(4, 6));
            } else if (digits.length === 8) {
                day = Number(digits.slice(0, 2));
                month = Number(digits.slice(2, 4));
                year = Number(digits.slice(4, 8));
            } else {
                return null;
            }
        }
    }

    if (!year || month < 1 || month > 12 || day < 1 || day > 31) return null;
    if (year < 2000 || year > 2100) return null;
    const date = new Date(year, month - 1, day);
    if (
        date.getFullYear() !== year ||
        date.getMonth() !== month - 1 ||
        date.getDate() !== day
    ) return null;

    const dd = String(day).padStart(2, '0');
    const mm = String(month).padStart(2, '0');
    const yyyy = String(year);
    return {
        iso: `${yyyy}-${mm}-${dd}`,
        display: `${dd}-${mm}-${yyyy}`,
    };
}

function formatPurchaseDateDisplay(value) {
    if (!value) return '';
    const parsed = parsePurchaseDateParts(value);
    if (parsed) return parsed.display;
    return String(value).trim();
}

function normalizePurchaseDate(value) {
    const parsed = parsePurchaseDateParts(value);
    return parsed ? parsed.iso : '';
}

function finalizePurchaseDateInput(input, showErrorToast = false) {
    if (!input) return true;
    const raw = input.value.trim();
    if (!raw) {
        input.classList.remove('is-invalid');
        return true;
    }
    const parsed = parsePurchaseDateParts(raw);
    if (parsed) {
        input.value = parsed.display;
        input.classList.remove('is-invalid');
        return true;
    }
    input.classList.add('is-invalid');
    if (showErrorToast && typeof showToast === 'function') {
        showToast('Enter a valid date (e.g. 25-12-26 or 25-12-2026)', 'error');
    }
    return false;
}

function attachPurchaseDateFormatter(input) {
    if (!input) return;
    input.addEventListener('input', () => {
        input.classList.remove('is-invalid');
        const raw = input.value.trim();
        if (/^\d{4}-\d{2}-\d{2}/.test(raw)) {
            input.value = formatPurchaseDateDisplay(raw);
            return;
        }
        const digits = raw.replace(/\D/g, '').slice(0, 8);
        if (digits.length <= 2) input.value = digits;
        else if (digits.length <= 4) input.value = `${digits.slice(0, 2)}-${digits.slice(2)}`;
        else input.value = `${digits.slice(0, 2)}-${digits.slice(2, 4)}-${digits.slice(4)}`;
    });
    input.addEventListener('blur', () => {
        finalizePurchaseDateInput(input, false);
    });
    input.addEventListener('change', () => {
        finalizePurchaseDateInput(input, false);
    });
}
window.parsePurchaseDateParts = parsePurchaseDateParts;
window.formatPurchaseDateDisplay = formatPurchaseDateDisplay;
window.normalizePurchaseDate = normalizePurchaseDate;

function getCookie(name) {
    let cookieValue = null;
    if (document.cookie && document.cookie !== '') {
        const cookies = document.cookie.split(';');
        for (let i = 0; i < cookies.length; i++) {
            const cookie = cookies[i].trim();
            if (cookie.substring(0, name.length + 1) === (name + '=')) {
                cookieValue = decodeURIComponent(cookie.substring(name.length + 1));
                break;
            }
        }
    }
    return cookieValue;
}
window.getCookie = getCookie;

function getCsrfToken() {
    let token = getCookie('csrftoken');
    if (!token) token = document.querySelector('input[name="csrfmiddlewaretoken"]')?.value;
    if (!token) token = window.EP_CONFIG?.csrfToken;
    if (!token) token = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');
    return token || '';
}
window.getCsrfToken = getCsrfToken;

/**
 * ══════════════════════════════════════════════════════════════════════
 * 1. UI FEEDBACK UTILITIES (Toast & Loader)
 * ══════════════════════════════════════════════════════════════════════
 */
let _epToastTimer = null;
function showToast(msg, type = 'success') {
    let toast = document.getElementById('epToast');
    if (!toast) {
        toast = document.createElement('div');
        toast.id = 'epToast';
        toast.className = 'ep-toast';
        document.body.appendChild(toast);
    }
    if (_epToastTimer) clearTimeout(_epToastTimer);
    const icon = type === 'error' ? '<i class="fas fa-exclamation-circle me-2"></i>' : '<i class="fas fa-check-circle me-2"></i>';
    toast.innerHTML = icon + '<span>' + msg + '</span>';
    toast.className = 'ep-toast ' + (type === 'error' ? 'error' : '');
    toast.classList.add('show');
    _epToastTimer = setTimeout(() => {
        toast.classList.remove('show');
    }, 4500);
}
window.showToast = showToast;

function showLoader(text = 'Please wait...') {
    const loader = document.getElementById('universalLoader');
    if (loader) {
        const textEl = loader.querySelector('.loader-text');
        if (textEl) textEl.textContent = text;
        loader.classList.remove('d-none');
        loader.setAttribute('aria-busy', 'true');
    }
}
window.showLoader = showLoader;

function hideLoader() {
    const loader = document.getElementById('universalLoader');
    if (loader) {
        loader.classList.add('d-none');
        loader.setAttribute('aria-busy', 'false');
    }
}
window.hideLoader = hideLoader;

/**
 * ══════════════════════════════════════════════════════════════════════
 * 2. EXPIRY DATE HELPER (Single Source of Truth for Expiry Parsing & Masking)
 * ══════════════════════════════════════════════════════════════════════
 */
const ExpiryDateHelper = {
    CURRENT_CENTURY: Math.floor(new Date().getFullYear() / 100) * 100,

    parse(raw) {
        if (!raw || typeof raw !== 'string') return null;
        const cleaned = raw.trim().replace(/[\/\.\s_]+/g, '-');
        let month = null;
        let year = null;

        if (cleaned.includes('-')) {
            const parts = cleaned.split('-').filter(Boolean);
            if (parts.length === 2) {
                const [p1, p2] = parts;
                if (p1.length === 4 && p2.length <= 2) {
                    year = parseInt(p1, 10);
                    month = parseInt(p2, 10);
                } else {
                    month = parseInt(p1, 10);
                    year = parseInt(p2, 10);
                }
            }
        } else {
            const digits = cleaned.replace(/\D/g, '');
            if (digits.length === 3) {
                month = parseInt(digits.substring(0, 1), 10);
                year = parseInt(digits.substring(1), 10);
            } else if (digits.length === 4) {
                month = parseInt(digits.substring(0, 2), 10);
                year = parseInt(digits.substring(2), 10);
            } else if (digits.length === 6) {
                const first4 = parseInt(digits.substring(0, 4), 10);
                if (first4 >= 2000 && first4 <= 2100) {
                    year = first4;
                    month = parseInt(digits.substring(4), 10);
                } else {
                    month = parseInt(digits.substring(0, 2), 10);
                    year = parseInt(digits.substring(2), 10);
                }
            }
        }

        if (month === null || year === null || isNaN(month) || isNaN(year)) return null;
        if (month < 1 || month > 12) return null;

        if (year < 100) year = this.CURRENT_CENTURY + year;
        if (year < 2000 || year > 2100) return null;

        const monthStr = String(month).padStart(2, '0');
        const shortYear = String(year).slice(-2);

        return {
            month,
            year,
            iso: `${year}-${monthStr}`,
            display: `${monthStr}-${shortYear}`
        };
    },

    formatDisplay(month, year) {
        if (!month || !year) return '';
        return `${String(month).padStart(2, '0')}-${String(year).slice(-2)}`;
    },

    attachAutoFormatter(inputEl, onSyncCallback) {
        if (!inputEl) return;
        let isDeleting = false;

        inputEl.addEventListener('keydown', (e) => {
            isDeleting = (e.key === 'Backspace' || e.key === 'Delete');
        });

        inputEl.addEventListener('input', () => {
            let val = inputEl.value;
            let raw = val.replace(/[^0-9\/\-\s]/g, '').replace(/[\/\s]+/g, '-');

            if (!isDeleting) {
                const digits = raw.replace(/\D/g, '');
                if (raw.indexOf('-') === -1) {
                    if (digits.length === 1 && parseInt(digits, 10) > 1) {
                        raw = `0${digits}-`;
                    } else if (digits.length === 2) {
                        const m = parseInt(digits, 10);
                        if (m >= 1 && m <= 12) {
                            raw = `${digits}-`;
                        }
                    } else if (digits.length === 3) {
                        raw = `0${digits[0]}-${digits.slice(1)}`;
                    } else if (digits.length >= 4) {
                        raw = `${digits.slice(0, 2)}-${digits.slice(2, 6)}`;
                    }
                }
            }

            inputEl.value = raw.slice(0, 7);
            if (typeof onSyncCallback === 'function') onSyncCallback();
        });

        inputEl.addEventListener('blur', () => {
            const parsed = ExpiryDateHelper.parse(inputEl.value);
            if (parsed) {
                inputEl.value = parsed.display;
            }
            if (typeof onSyncCallback === 'function') onSyncCallback();
        });
    }
};
window.ExpiryDateHelper = ExpiryDateHelper;
window.parseExpiryInput = function(raw) { return ExpiryDateHelper.parse(raw); };
window.formatExpiryDisplay = function(m, y) { return ExpiryDateHelper.formatDisplay(m, y); };

/**
 * ══════════════════════════════════════════════════════════════════════
 * 3. SEARCHABLE QUICK-SELECT DROPDOWN MANAGER
 * ══════════════════════════════════════════════════════════════════════
 */
function initQuickSelect(selectId) {
    const sel = document.getElementById(selectId);
    const input = document.getElementById('qs-input-' + selectId);
    const drop = document.getElementById('qs-drop-' + selectId);
    const clearBtn = document.getElementById('qs-clear-' + selectId);
    if (!sel || !input || !drop) return;

    let activeIdx = -1;
    let filtered = [];

    function getOptions() {
        return Array.from(sel.options)
            .filter(o => o.value !== '')
            .map(o => ({ value: o.value, text: o.text.trim() }));
    }

    function highlight(items) {
        items.forEach((el, i) => {
            el.classList.toggle('qs-active', i === activeIdx);
            if (i === activeIdx) el.scrollIntoView({ block: 'nearest' });
        });
    }

    function renderDrop(opts) {
        filtered = opts;
        activeIdx = opts.length > 0 ? 0 : -1;
        drop.innerHTML = '';
        if (opts.length === 0) {
            drop.innerHTML = '<div class="qs-empty">No results found</div>';
        } else {
            opts.forEach((opt, i) => {
                const div = document.createElement('div');
                div.className = 'qs-item' + (i === 0 ? ' qs-active' : '');
                div.textContent = opt.text;
                div.addEventListener('mousedown', e => { e.preventDefault(); pick(opt); });
                div.addEventListener('mouseover', () => {
                    activeIdx = i;
                    highlight(drop.querySelectorAll('.qs-item'));
                });
                drop.appendChild(div);
            });
        }
        drop.style.display = 'block';
    }

    function pick(opt) {
        sel.value = opt.value;
        input.value = opt.text;
        drop.style.display = 'none';
        if (clearBtn) clearBtn.style.display = 'inline-block';
        activeIdx = -1;
        input.blur();
    }

    input.addEventListener('focus', () => {
        input.value ? renderDrop(getOptions().filter(o => o.text.toLowerCase().includes(input.value.toLowerCase()))) : renderDrop(getOptions());
    });

    input.addEventListener('input', () => {
        const q = input.value.trim().toLowerCase();
        if (!q) { sel.value = ''; if (clearBtn) clearBtn.style.display = 'none'; }
        renderDrop(getOptions().filter(o => o.text.toLowerCase().includes(q)));
    });

    input.addEventListener('keydown', e => {
        const items = drop.querySelectorAll('.qs-item');
        if (drop.style.display === 'none') {
            if (e.key === 'ArrowDown' || e.key === 'Enter') { e.preventDefault(); renderDrop(getOptions()); }
            return;
        }
        if (e.key === 'ArrowDown') {
            e.preventDefault();
            activeIdx = Math.min(activeIdx + 1, filtered.length - 1);
            highlight(items);
        } else if (e.key === 'ArrowUp') {
            e.preventDefault();
            activeIdx = Math.max(activeIdx - 1, 0);
            highlight(items);
        } else if (e.key === 'Enter' || e.key === 'Tab') {
            if (activeIdx >= 0 && filtered[activeIdx]) {
                e.preventDefault();
                pick(filtered[activeIdx]);
            }
        } else if (e.key === 'Escape') {
            drop.style.display = 'none';
            activeIdx = -1;
        }
    });

    document.addEventListener('mousedown', e => {
        const wrap = document.getElementById('qs-wrap-' + selectId);
        if (wrap && !wrap.contains(e.target)) drop.style.display = 'none';
    });
}
window.initQuickSelect = initQuickSelect;

window.qsClear = function(selectId) {
    const sel = document.getElementById(selectId);
    const input = document.getElementById('qs-input-' + selectId);
    const btn = document.getElementById('qs-clear-' + selectId);
    const drop = document.getElementById('qs-drop-' + selectId);
    if (sel) sel.value = '';
    if (input) input.value = '';
    if (btn) btn.style.display = 'none';
    if (drop) drop.style.display = 'none';
    input && input.focus();
};

window.qsReset = function(selectId) {
    window.qsClear(selectId);
};

/**
 * ══════════════════════════════════════════════════════════════════════
 * 4. MASTER MODAL HANDLER
 * ══════════════════════════════════════════════════════════════════════
 */
let masterOriginalParent = null;
let masterOriginalNextSibling = null;
let quickAddFocusTrap = null;

function openMasterAddModal(masterType, selectId, title, fieldName) {
    document.getElementById('masterAddType').value = masterType;
    document.getElementById('masterSelectId').value = selectId;
    document.getElementById('masterFieldName').value = fieldName;
    document.getElementById('masterAddTitle').innerHTML = `<i class="fas fa-plus-circle me-2" style="color:var(--brand);"></i>Add ${title}`;
    document.getElementById('masterAddLabel').innerText = `${title} Name *`;
    document.getElementById('masterAddValue').value = '';
    document.getElementById('masterAddExtraValue').value = '';

    const extraRow = document.getElementById('masterAddExtraRow');
    const extraLabel = document.getElementById('masterAddExtraLabel');
    if (masterType === 'product-tax') {
        extraLabel.innerText = 'Tax Rate (%)';
        document.getElementById('masterAddExtraValue').type = 'number';
        document.getElementById('masterAddExtraValue').placeholder = 'Enter tax rate';
        extraRow.style.display = 'block';
    } else if (masterType === 'drug-company') {
        extraLabel.innerText = 'Short Name';
        document.getElementById('masterAddExtraValue').type = 'text';
        document.getElementById('masterAddExtraValue').placeholder = 'Enter short name';
        extraRow.style.display = 'block';
    } else {
        extraRow.style.display = 'none';
    }

    const masterModalEl = document.getElementById('masterAddModal');
    const quickModalEl = document.getElementById('quickAddModal');
    const showMasterOverlay = () => {
        if (!masterOriginalParent) {
            masterOriginalParent = masterModalEl.parentNode;
            masterOriginalNextSibling = masterModalEl.nextSibling;
        }
        if (masterModalEl.parentNode !== quickModalEl) {
            quickModalEl.appendChild(masterModalEl);
        }
        const quickModalInstance = bootstrap.Modal.getInstance(quickModalEl);
        if (quickModalInstance && quickModalInstance._focustrap) {
            quickAddFocusTrap = quickModalInstance._focustrap;
            quickAddFocusTrap.deactivate();
        }
        masterModalEl.style.display = 'block';
        masterModalEl.style.setProperty('z-index', '1200', 'important');
        masterModalEl.setAttribute('aria-hidden', 'false');
        masterModalEl.classList.add('show');
        document.body.classList.add('modal-open');
        document.getElementById('masterAddValue').focus();
    };

    if (selectId.indexOf('quick') === 0 && !quickModalEl.classList.contains('show')) {
        bootstrap.Modal.getOrCreateInstance(quickModalEl).show();
        setTimeout(showMasterOverlay, 180);
    } else {
        showMasterOverlay();
    }
}
window.openMasterAddModal = openMasterAddModal;

window.closeMasterAddModal = function() {
    const masterModalEl = document.getElementById('masterAddModal');
    masterModalEl.classList.remove('show');
    masterModalEl.style.display = 'none';
    masterModalEl.setAttribute('aria-hidden', 'true');
    if (masterOriginalParent) {
        masterOriginalParent.insertBefore(masterModalEl, masterOriginalNextSibling);
        masterOriginalParent = null;
        masterOriginalNextSibling = null;
    }
    if (quickAddFocusTrap) {
        quickAddFocusTrap.activate();
        quickAddFocusTrap = null;
    }
    if (document.getElementById('quickAddModal').classList.contains('show')) {
        document.body.classList.add('modal-open');
    }
};

async function submitMasterAdd() {
    const masterType = document.getElementById('masterAddType').value;
    const selectId = document.getElementById('masterSelectId').value;
    const fieldName = document.getElementById('masterFieldName').value;
    const value = document.getElementById('masterAddValue').value.trim();
    const extraValue = document.getElementById('masterAddExtraValue').value.trim();

    if (!value) {
        showToast('Please enter a value', 'error');
        return;
    }

    const formData = new FormData();
    formData.append(fieldName, value);
    formData.append('csrfmiddlewaretoken', getCsrfToken());

    if (masterType === 'product-tax') {
        formData.append('tax_rate', extraValue || value);
    }
    if (masterType === 'drug-company') {
        formData.append('sht_name', extraValue);
    }

    const saveBtn = document.getElementById('masterAddSaveBtn');
    saveBtn.disabled = true;
    saveBtn.innerHTML = '<i class="fas fa-spinner fa-spin me-1"></i> Saving';

    try {
        const response = await fetch(`/type/${masterType}/`, {
            method: 'POST',
            headers: { 
                'X-Requested-With': 'XMLHttpRequest',
                'X-CSRFToken': getCsrfToken()
            },
            body: formData
        });
        const data = await response.json();

        if (!data.success) {
            throw new Error(data.error || 'Unable to save');
        }

        let selectEl = document.getElementById(selectId);
        if (!selectEl && selectId) {
            const selectIdLower = selectId.toLowerCase();
            selectEl = Array.from(document.querySelectorAll('select')).find(el => el.id.toLowerCase() === selectIdLower);
        }
        if (selectEl) {
            const actualSelectId = selectEl.id;
            const option = new Option(data.name, data.id, true, true);
            selectEl.add(option);
            selectEl.value = String(data.id);
            
            const visualInput = document.getElementById('qs-input-' + actualSelectId);
            if (visualInput) visualInput.value = data.name;
            const clearBtn = document.getElementById('qs-clear-' + actualSelectId);
            if (clearBtn) clearBtn.style.display = 'inline-block';
            selectEl.dispatchEvent(new Event('change', { bubbles: true }));
        }

        closeMasterAddModal();
        if (selectId.indexOf('quick') === 0) {
            document.getElementById('quickName')?.focus();
        }
        showToast(`${data.name} added successfully`);
    } catch (err) {
        showToast(err.message || 'Save failed', 'error');
    } finally {
        saveBtn.disabled = false;
        saveBtn.innerHTML = '<i class="fas fa-save me-1"></i> Save';
    }
}
window.submitMasterAdd = submitMasterAdd;

/**
 * ══════════════════════════════════════════════════════════════════════
 * 5. CALCULATIONS & GST ENGINE
 * ══════════════════════════════════════════════════════════════════════
 */
function updateUnitPreview() {
    if (!selectedProduct) { document.getElementById('unitPreview').innerText = ''; return; }
    let qty = parseFloat(document.getElementById('itemQty').value) || 0;
    let free = parseFloat(document.getElementById('itemFreeQty').value) || 0;
    let units = (qty + free) * (selectedProduct.conversion_factor || 1);
    document.getElementById('unitPreview').innerHTML = `<i class="fas fa-cubes"></i> Total units: ${units} units`;
    updateItemTotal();
}
window.updateUnitPreview = updateUnitPreview;

function updateItemTotal() {
    const qty = parseFloat(document.getElementById('itemQty').value) || 0;
    const price = parseFloat(document.getElementById('itemPrice').value) || 0;
    const taxPct = parseFloat(document.getElementById('itemTax').value) || 0;
    const discPct = parseFloat(document.getElementById('itemDisc').value) || 0;
    const subTotal = qty * price;
    const discAmt = (subTotal * discPct) / 100;
    const taxable = subTotal - discAmt;

    const amountEl = document.getElementById('itemAmount');
    if (amountEl) amountEl.value = taxable.toFixed(2);

    const el = document.getElementById('itemTotalDisplay');
    if (!el) return;
    const taxAmt = (taxable * taxPct) / 100;
    const total = taxable + taxAmt;
    el.textContent = '₹' + total.toFixed(2);
    if (total > 0) {
        el.style.borderColor = '#16a34a';
        el.style.color = '#15803d';
    } else {
        el.style.borderColor = '#22c55e';
        el.style.color = '#1a7a4a';
    }
}
window.updateItemTotal = updateItemTotal;

function calculateDiscount(changed) {
    const sub = items.reduce((s, i) => {
        const qty = parseFloat(i.quantity) || 0;
        const price = parseFloat(i.purchase_price) || 0;
        const itemDisc = parseFloat(i.discount_percentage) || 0;
        const itemSub = qty * price;
        const itemDiscAmt = (itemSub * itemDisc) / 100;
        return s + (itemSub - itemDiscAmt);
    }, 0);

    let discAmt = parseFloat(document.getElementById('summaryDiscount').value) || 0;
    let discPerc = parseFloat(document.getElementById('summaryDiscountPerc').value) || 0;

    if (changed === 'perc') {
        discAmt = (sub * discPerc) / 100;
        document.getElementById('summaryDiscount').value = discAmt.toFixed(2);
    } else {
        if (sub > 0) discPerc = (discAmt / sub) * 100;
        document.getElementById('summaryDiscountPerc').value = discPerc.toFixed(2);
    }

    calculateDiscountStateReset();
    calculateSummary();
}
function calculateDiscountStateReset() {
    window.__purchaseManualRoundOff = false;
}
window.calculateDiscount = calculateDiscount;

function calculateSummary(options = {}) {
    const roundOffInput = document.getElementById('summaryRoundOff');
    const safeMoney = (value) => Number(Math.round((Number(value) || 0) * 100) / 100);
    const toCents = (value) => Math.round((Number(value) || 0) * 100);
    const sumMoney = (values) => values.reduce((total, value) => total + toCents(value), 0) / 100;

    const originalSub = items.reduce((s, i) => {
        const qty = parseFloat(i.quantity) || 0;
        const price = parseFloat(i.purchase_price) || 0;
        const itemDisc = parseFloat(i.discount_percentage) || 0;
        const itemSub = safeMoney(qty * price);
        const itemDiscAmt = safeMoney((itemSub * itemDisc) / 100);
        return safeMoney(s + (itemSub - itemDiscAmt));
    }, 0);

    const taxSum = sumMoney(items.map(i => parseFloat(i.tax_amount) || 0));

    let discAmt = parseFloat(document.getElementById('summaryDiscount').value) || 0;
    let discPerc = parseFloat(document.getElementById('summaryDiscountPerc').value) || 0;

    const discountRatio = originalSub > 0 ? discAmt / originalSub : 0;
    const effectiveSub = safeMoney(originalSub * (1 - discountRatio));
    const effectiveTax = safeMoney(taxSum * (1 - discountRatio));

    const gstMap = {};
    items.forEach(i => {
        const rate = parseFloat(i.tax_percentage) || 0;
        const adjustedTax = safeMoney((parseFloat(i.tax_amount) || 0) * (1 - discountRatio));
        const cgst = safeMoney(adjustedTax / 2);
        const sgst = safeMoney(adjustedTax / 2);

        if (!gstMap[rate]) gstMap[rate] = { total: 0, cgst: 0, sgst: 0 };
        gstMap[rate].total += adjustedTax;
        gstMap[rate].cgst += cgst;
        gstMap[rate].sgst += sgst;
    });

    const gstDiv = document.getElementById('gstBifurcationSection');
    if (Object.keys(gstMap).length === 0) {
        gstDiv.innerHTML = '';
    } else {
        let html = '';
        Object.keys(gstMap).sort((a, b) => parseFloat(a) - parseFloat(b)).forEach(rate => {
            const g = gstMap[rate];
            g.total = safeMoney(g.total);
            g.cgst = safeMoney(g.total / 2);
            g.sgst = safeMoney(g.total - g.cgst);
            const cgstR = parseFloat(rate) / 2;
            const sgstR = parseFloat(rate) / 2;
            html += `
            <div style="background:#f8f9ff; border-radius:8px; padding:6px 10px; margin-bottom:6px; border-left:3px solid #6366f1;">
                <div class="d-flex justify-content-between fw-semibold" style="font-size:0.78rem; color:#4338ca;">
                    <span>GST @ ${rate}%</span>
                    <span>₹${Number(g.total).toFixed(2)}</span>
                </div>
                <div class="d-flex justify-content-between" style="font-size:0.72rem; color:#6b7280; padding-left:8px;">
                    <span>CGST @ ${cgstR}%</span>
                    <span>₹${Number(g.cgst).toFixed(2)}</span>
                </div>
                <div class="d-flex justify-content-between" style="font-size:0.72rem; color:#6b7280; padding-left:8px;">
                    <span>SGST @ ${sgstR}%</span>
                    <span>₹${Number(g.sgst).toFixed(2)}</span>
                </div>
            </div>`;
        });
        gstDiv.innerHTML = html;
    }

    const netBeforeRound = safeMoney(effectiveSub + effectiveTax);
    const preserveInput = Boolean(options.preserveRoundOffInput);
    let roundOff = 0;
    let grandRounded = netBeforeRound;

    if (window.__purchaseManualRoundOff && roundOffInput) {
        const manualVal = parseFloat(roundOffInput.value);
        roundOff = Number.isFinite(manualVal) ? safeMoney(manualVal) : 0;
        grandRounded = safeMoney(netBeforeRound + roundOff);
    } else {
        grandRounded = items.length === 0 ? 0 : Math.round(netBeforeRound);
        roundOff = items.length === 0 ? 0 : safeMoney(grandRounded - netBeforeRound);
        if (roundOffInput && !preserveInput) {
            roundOffInput.value = roundOff.toFixed(2);
        }
    }

    document.getElementById('summarySubTotal').innerHTML = `₹${Number(originalSub).toFixed(2)}`;
    document.getElementById('summaryTax').innerHTML = `₹${Number(effectiveTax).toFixed(2)}`;
    document.getElementById('summaryGrandTotal').innerHTML = `₹${grandRounded.toFixed(2)}`;

    const roundOffRow = document.getElementById('roundOffRow');
    if (roundOffRow) {
        roundOffRow.style.display = 'flex';
        const roundOffSign = document.getElementById('roundOffSign');
        if (roundOffSign) {
            roundOffSign.textContent = roundOff > 0 ? '(increase)' : roundOff < 0 ? '(decrease)' : '';
            roundOffSign.className = `ms-1 small ${roundOff < 0 ? 'text-danger' : 'text-success'}`;
        }
    }
}
window.calculateSummary = calculateSummary;

/**
 * ══════════════════════════════════════════════════════════════════════
 * 6. TABLE & ITEM ADD/REMOVE ENGINE
 * ══════════════════════════════════════════════════════════════════════
 */
async function addItem() {
    if (!selectedProduct) { 
        showToast('Please select a product from search', 'error'); 
        return; 
    }
    
    const batch = document.getElementById('itemBatch').value.trim().toUpperCase();
    let expiry = document.getElementById('itemExpiry').value;
    const qty = parseFloat(document.getElementById('itemQty').value) || 0;
    const freeQty = parseFloat(document.getElementById('itemFreeQty').value) || 0;
    const price = parseFloat(document.getElementById('itemPrice').value);
    const taxPerc = parseFloat(document.getElementById('itemTax').value) || 0;
    const discPerc = parseFloat(document.getElementById('itemDisc').value) || 0;
    let mrp = parseFloat(document.getElementById('itemMrp').value);

    if (!batch) { showToast('Batch number required', 'error'); return; }

    const expiryExempt = isExpiryExemptProduct(selectedProduct);
    if (!expiry) {
        if (expiryExempt) {
            expiry = '2099-12';
        } else {
            showToast('Expiry required', 'error');
            return;
        }
    }

    if (qty <= 0 && freeQty <= 0) {
        showToast('Either Qty or Free quantity must be greater than 0', 'error');
        return;
    }
    if (isNaN(price) || price <= 0) { 
        showToast('Valid cost price required', 'error'); 
        return; 
    }
    if (isNaN(mrp) || mrp <= 0) mrp = price * 1.2;

    const subTotal = qty * price;
    const discAmount = (subTotal * discPerc) / 100;
    const taxable = subTotal - discAmount;
    const taxAmount = Math.round(((taxable * taxPerc) / 100) * 100) / 100;
    const totalWithTax = Math.round((taxable + taxAmount) * 100) / 100;
    const totalUnits = (qty + freeQty) * (selectedProduct.conversion_factor || 1);

    items.push({
        product_id: selectedProduct.id, 
        name: selectedProduct.name, 
        packing: selectedProduct.packing || '',
        product_type_name: selectedProduct.product_type_name || '',
        schedule_name: selectedProduct.schedule_name || '',
        batch_number: batch, 
        expiry_date: expiry + "-01", 
        quantity: qty, 
        free_quantity: freeQty,
        total_units: totalUnits, 
        purchase_price: price, 
        tax_percentage: taxPerc, 
        discount_percentage: discPerc,
        tax_amount: taxAmount,
        mrp: mrp, 
        sale_price: mrp / (selectedProduct.conversion_factor || 1), 
        total: totalWithTax
    });

    const addedProdName = selectedProduct ? selectedProduct.name : 'Item';
    renderTable();
    resetAddForm();
    showToast(`${addedProdName} added (Batch: ${batch})`);
}
window.addItem = addItem;

function resetAddForm() {
    document.getElementById('itemBatch').value = '';
    document.getElementById('itemExpiry').value = '';
    const expiryFormat = window.EP_CONFIG?.expiryFormat || 'text';
    if (expiryFormat === 'dropdown') {
        document.getElementById('itemExpiryMonth').value = '';
        document.getElementById('itemExpiryYear').value = '';
        document.getElementById('itemExpiryMonth').classList.remove('is-invalid');
        document.getElementById('itemExpiryYear').classList.remove('is-invalid');
    } else {
        const expInput = document.getElementById('itemExpiryInput');
        if (expInput) {
            expInput.value = '';
            expInput.classList.remove('is-invalid');
        }
    }
    document.getElementById('expiryHint').style.display = 'none';
    document.getElementById('itemQty').value = '1';
    document.getElementById('itemFreeQty').value = '0';
    document.getElementById('itemPrice').value = '';
    document.getElementById('itemDisc').value = '0';
    document.getElementById('itemAmount').value = '0.00';
    document.getElementById('itemMrp').value = '';
    document.getElementById('productInfo').style.display = 'none';
    document.getElementById('unitPreview').innerHTML = '';
    updateExpiryRequirement(null);
    selectedProduct = null;
    document.getElementById('productSearch').value = '';
    document.getElementById('itemTax').value = '0';
    hideInlinePrevPurchases();
    window._autoFilledBatchKey = null;
    const suggestionsDiv = document.getElementById('batchSuggestions');
    if (suggestionsDiv) {
        suggestionsDiv.innerHTML = '';
        suggestionsDiv.classList.remove('show');
    }
    currentBatchHistory = [];
    const totalDisp = document.getElementById('itemTotalDisplay');
    if (totalDisp) { totalDisp.textContent = '₹0.00'; totalDisp.style.borderColor='#22c55e'; totalDisp.style.color='#1a7a4a'; }
    document.getElementById('productSearch').focus();
}
window.resetAddForm = resetAddForm;

function renderTable() {
    window.__purchaseManualRoundOff = false;
    const tbody = document.getElementById('itemsTbody');
    document.getElementById('itemCount').innerText = `${items.length} item${items.length !== 1 ? 's' : ''}`;
    if (items.length === 0) {
        tbody.innerHTML = `<tr><td colspan="13"><div class="empty-state text-center p-4">No items added.</div></td></tr>`;
        calculateSummary();
        return;
    }
    tbody.innerHTML = '';
    items.forEach((item, idx) => {
        let expiryShort = '—';
        if (item.expiry_date) {
            const exp = String(item.expiry_date);
            expiryShort = exp.length >= 7 ? exp.substring(0, 7) : exp;
        }
        const tr = document.createElement('tr');
        tr.innerHTML = `
            <td><strong>${item.name}</strong><div class="small text-muted">${item.packing || ''}</div></td>
            <td><span class="badge-batch">${item.batch_number || '—'}</span></td>
            <td>${expiryShort}</td>
            <td>${item.quantity}</td><td class="text-success">+${item.free_quantity || 0}</td>
            <td>${item.tax_percentage || 0}%</td>
            <td>₹${(item.purchase_price || 0).toFixed(2)}</td>
            <td>${item.discount_percentage || 0}%</td>
            <td>₹${((item.quantity * item.purchase_price) * (1 - (item.discount_percentage || 0) / 100)).toFixed(2)}</td>
            <td>₹${(item.mrp || 0).toFixed(2)}</td>
            <td>₹${(item.tax_amount || 0).toFixed(2)}</td>
            <td>₹${(item.total || 0).toFixed(2)}</td>
            <td class="d-flex gap-1">
                <button class="btn-edit-item" onclick="openEditModal(${idx})" title="Edit"><i class="fas fa-pencil-alt"></i></button>
                <button class="btn-remove" onclick="removeItem(${idx})"><i class="fas fa-trash-alt"></i></button>
            </td>
        `;
        tbody.appendChild(tr);
    });
    calculateSummary();
    savePurchaseDraft();
}
window.renderTable = renderTable;

function removeItem(index) {
    items.splice(index, 1);
    renderTable();
    showToast('Item removed');
}
window.removeItem = removeItem;

function isExpiryExemptProduct(product) {
    const typeName = String(product?.product_type_name || product?.type_name || '').trim().toUpperCase();
    const scheduleName = String(product?.schedule_name || '').trim().toUpperCase();
    return ['GENERAL', 'SURGICAL', 'AYURVEDIC'].includes(typeName) ||
        ['GENERAL', 'AYURVEDIC'].includes(scheduleName);
}

function updateExpiryRequirement(product) {
    const requiredMark = document.getElementById('expiryRequiredMark');
    if (requiredMark) requiredMark.classList.toggle('d-none', isExpiryExemptProduct(product));
}

/**
 * ══════════════════════════════════════════════════════════════════════
 * 7. BATCH & PREVIOUS PURCHASES ENGINE
 * ══════════════════════════════════════════════════════════════════════
 */
function ensureExpiryYearOption(selectEl, yearStr) {
    if (!selectEl || !yearStr) return;
    const target = String(yearStr);
    const exists = Array.from(selectEl.options).some(opt => opt.value === target);
    if (!exists) {
        selectEl.add(new Option(target, target));
    }
}

function applyPreviousBatchMatchIfFound(rawBatch) {
    if (!selectedProduct || !Array.isArray(currentBatchHistory) || currentBatchHistory.length === 0) {
        return false;
    }
    const batchVal = String(rawBatch || '').trim().toUpperCase();
    if (!batchVal) {
        window._autoFilledBatchKey = null;
        return false;
    }

    const matched = currentBatchHistory.find(
        b => String(b.batch_number || '').trim().toUpperCase() === batchVal
    );
    if (!matched) {
        window._autoFilledBatchKey = null;
        return false;
    }

    const matchKey = `${selectedProduct.id}:${batchVal}`;
    if (window._autoFilledBatchKey === matchKey) {
        return true;
    }
    window._autoFilledBatchKey = matchKey;

    if (matched.expiry_date) {
        const parsed = ExpiryDateHelper.parse(String(matched.expiry_date));
        const expiryFormat = window.EP_CONFIG?.expiryFormat || 'text';
        if (parsed) {
            const isSentinel = parsed.year === 2099 && parsed.month === 12;
            if (expiryFormat === 'dropdown') {
                const mSel = document.getElementById('itemExpiryMonth');
                const ySel = document.getElementById('itemExpiryYear');
                if (isSentinel) {
                    if (mSel) mSel.value = '';
                    if (ySel) ySel.value = '';
                } else {
                    ensureExpiryYearOption(ySel, String(parsed.year));
                    if (mSel) mSel.value = String(parsed.month).padStart(2, '0');
                    if (ySel) ySel.value = String(parsed.year);
                }
            } else {
                const expInput = document.getElementById('itemExpiryInput');
                if (expInput) expInput.value = isSentinel ? '' : parsed.display;
            }
            const hiddenExp = document.getElementById('itemExpiry');
            if (hiddenExp) hiddenExp.value = parsed.iso;
            if (typeof window.syncExpiryHidden === 'function') window.syncExpiryHidden();
        }
    }

    const priceEl = document.getElementById('itemPrice');
    if (priceEl && matched.purchase_price !== undefined && matched.purchase_price !== null && Number(matched.purchase_price) > 0) {
        priceEl.value = Number(matched.purchase_price).toFixed(2);
    }

    updateUnitPreview();
    updateItemTotal();
    showToast(`Batch ${matched.batch_number} matched — Expiry & Pur Rate filled`, 'success');
    return true;
}
window.applyPreviousBatchMatchIfFound = applyPreviousBatchMatchIfFound;

async function fetchBatchHistory(productId) {
    const suggestionsDiv = document.getElementById('batchSuggestions');
    if (suggestionsDiv) {
        suggestionsDiv.innerHTML = '';
        suggestionsDiv.classList.remove('show');
    }
    try {
        const response = await fetch(`/api/products/batch-history/?product_id=${productId}`, { silent: true });
        if (!response.ok) throw new Error('API not ready');
        const data = await response.json();
        currentBatchHistory = Array.isArray(data) ? data : [];
        const batchEl = document.getElementById('itemBatch');
        if (batchEl && batchEl.value.trim()) {
            applyPreviousBatchMatchIfFound(batchEl.value);
        }
    } catch (err) {
        console.warn("Batch history API fallback");
        currentBatchHistory = [];
    }
}

function updateSearchSelection() {
    const container = document.getElementById('searchResults');
    const items = container.querySelectorAll('button.search-item');
    items.forEach((el, idx) => {
        if (idx === searchSelectedIndex) {
            el.classList.add('selected-item');
            el.scrollIntoView({ block: 'nearest' });
        } else {
            el.classList.remove('selected-item');
        }
    });
}

async function openPreviousPurchases(productId, productName) {
    document.getElementById('purchasesModalProductName').textContent = productName;
    const tbody = document.querySelector('#previousPurchasesTable tbody');
    tbody.innerHTML = '<tr><td colspan="10" class="text-center py-4 text-muted"><i class="fas fa-spinner fa-spin"></i> Loading last purchases...</td></tr>';
    
    const modal = bootstrap.Modal.getOrCreateInstance(document.getElementById('previousPurchasesModal'));
    modal.show();

    try {
        const resp = await fetch(`/product-history/?product_id=${productId}&ajax=1`, {
            headers: { 'X-Requested-With': 'XMLHttpRequest' }
        });
        const data = await resp.json();
        tbody.innerHTML = '';
        
        if (!data.purchases || data.purchases.length === 0) {
            tbody.innerHTML = '<tr><td colspan="10" class="text-center py-4 text-muted">No purchase entries recorded for this medicine.</td></tr>';
        } else {
            data.purchases.slice(0, 7).forEach(p => {
                const row = document.createElement('tr');
                const mrpVal = (p.mrp !== undefined && p.mrp !== null) ? `₹${parseFloat(p.mrp).toFixed(2)}` : '-';
                row.innerHTML = `
                    <td>${p.date}</td>
                    <td><span class="badge bg-light text-dark border">${p.invoice_number}</span></td>
                    <td class="fw-bold text-dark">${p.supplier_name}</td>
                    <td><span class="badge bg-light text-secondary border">${p.batch_number}</span></td>
                    <td>${p.expiry_date}</td>
                    <td class="fw-bold">${p.quantity}</td>
                    <td class="text-success">+${p.free_quantity}</td>
                    <td class="fw-bold">₹${p.purchase_price.toFixed(2)}</td>
                    <td class="fw-bold text-secondary">${mrpVal}</td>
                    <td class="text-end fw-bold text-primary">₹${p.total.toFixed(2)}</td>
                `;
                tbody.appendChild(row);
            });
        }
    } catch (error) {
        tbody.innerHTML = '<tr><td colspan="10" class="text-center py-4 text-danger">Error loading purchases</td></tr>';
    }
}
window.openPreviousPurchases = openPreviousPurchases;

async function loadInlinePreviousPurchases(productId, productName) {
    const panel = document.getElementById('inlinePrevPurchases');
    const tbody = document.querySelector('#inlinePrevPurchasesTable tbody');
    document.getElementById('prevPurchaseProductName').textContent = productName;

    panel.style.display = 'block';
    tbody.innerHTML = '<tr><td colspan="10" class="text-center py-3 text-muted"><i class="fas fa-spinner fa-spin"></i> Loading previous purchases...</td></tr>';

    try {
        const resp = await fetch(`/product-history/?product_id=${productId}&ajax=1`, {
            headers: { 'X-Requested-With': 'XMLHttpRequest' }
        });
        const data = await resp.json();
        tbody.innerHTML = '';

        if (!data.purchases || data.purchases.length === 0) {
            tbody.innerHTML = '<tr><td colspan="10" class="text-center py-3 text-muted">No previous purchase entries for this medicine.</td></tr>';
            return;
        }

        data.purchases.slice(0, 5).forEach(p => {
            const row = document.createElement('tr');
            const mrpVal = (p.mrp !== undefined && p.mrp !== null) ? `₹${parseFloat(p.mrp).toFixed(2)}` : '-';
            row.innerHTML = `
                <td>${p.date}</td>
                <td><span class="badge bg-light text-dark border">${p.invoice_number}</span></td>
                <td class="fw-bold text-dark">${p.supplier_name}</td>
                <td><span class="badge bg-light text-secondary border">${p.batch_number}</span></td>
                <td>${p.expiry_date}</td>
                <td class="fw-bold">${p.quantity}</td>
                <td class="text-success">+${p.free_quantity}</td>
                <td class="fw-bold">₹${p.purchase_price.toFixed(2)}</td>
                <td class="fw-bold text-secondary">${mrpVal}</td>
                <td class="text-end fw-bold text-primary">₹${p.total.toFixed(2)}</td>
            `;
            tbody.appendChild(row);
        });
    } catch (error) {
        tbody.innerHTML = '<tr><td colspan="10" class="text-center py-3 text-danger">Error loading previous purchases</td></tr>';
    }
}
window.loadInlinePreviousPurchases = loadInlinePreviousPurchases;

function hideInlinePrevPurchases() {
    const panel = document.getElementById('inlinePrevPurchases');
    if (panel) panel.style.display = 'none';
}
window.hideInlinePrevPurchases = hideInlinePrevPurchases;

/**
 * ══════════════════════════════════════════════════════════════════════
 * 8. DRAFT SAVING & RECOVERY (SUPPORTS NEW ENTRY & EDIT MODE)
 * ══════════════════════════════════════════════════════════════════════
 */
function getPurchaseDraftKey() {
    const editId = window.EP_CONFIG?.editData?.invoice_id || window.EP_CONFIG?.editData?.id;
    return editId ? `easypharma_purchase_edit_draft_${editId}` : 'easypharma_purchase_draft_v1';
}

function savePurchaseDraft() {
    if (window.__isPurchaseSubmitting) return;
    try {
        const editId = window.EP_CONFIG?.editData?.invoice_id || window.EP_CONFIG?.editData?.id;
        const hasData = (items && items.length > 0) || 
                        Boolean(document.getElementById('invoiceNumber')?.value?.trim()) || 
                        Boolean(document.getElementById('supplierSelect')?.value);
        if (hasData) {
            const draft = {
                supplier_id: document.getElementById('supplierSelect')?.value || '',
                supplier_name: document.getElementById('supplierSearchInput')?.value || '',
                invoice_number: document.getElementById('invoiceNumber')?.value || '',
                purchase_date: document.getElementById('purchaseDate')?.value || '',
                discount_percentage: document.getElementById('summaryDiscountPerc')?.value || '0',
                discount_amount: document.getElementById('summaryDiscount')?.value || '0',
                round_off: document.getElementById('summaryRoundOff')?.value || '0.00',
                manual_round_off: Boolean(window.__purchaseManualRoundOff),
                payment_mode: document.getElementById('summaryPaymentMode')?.value || 'Cash',
                items: items,
                is_edit: Boolean(editId),
                edit_id: editId || null,
                timestamp: Date.now()
            };
            localStorage.setItem(getPurchaseDraftKey(), JSON.stringify(draft));
        } else {
            localStorage.removeItem(getPurchaseDraftKey());
        }
    } catch (e) {}
}
window.savePurchaseDraft = savePurchaseDraft;

function clearPurchaseDraft() {
    try {
        localStorage.removeItem(getPurchaseDraftKey());
        const editId = window.EP_CONFIG?.editData?.invoice_id || window.EP_CONFIG?.editData?.id;
        if (editId) {
            localStorage.removeItem(`easypharma_purchase_edit_draft_${editId}`);
        }
    } catch (e) {}
}
window.clearPurchaseDraft = clearPurchaseDraft;

function restorePurchaseDraft() {
    try {
        const key = getPurchaseDraftKey();
        const raw = localStorage.getItem(key);
        if (!raw) return;
        const draft = JSON.parse(raw);
        if (!draft) return;

        const isEdit = Boolean(window.EP_CONFIG?.editData);

        if (isEdit) {
            // In edit mode: restore if newly added items or modifications exist in draft
            if (Array.isArray(draft.items) && draft.items.length > 0) {
                const serverItems = window.EP_CONFIG.editData.items || [];
                const isDifferent = JSON.stringify(draft.items) !== JSON.stringify(serverItems);
                if (isDifferent) {
                    items = draft.items;
                    if (draft.discount_percentage && document.getElementById('summaryDiscountPerc')) {
                        document.getElementById('summaryDiscountPerc').value = draft.discount_percentage;
                    }
                    if (draft.discount_amount && document.getElementById('summaryDiscount')) {
                        document.getElementById('summaryDiscount').value = draft.discount_amount;
                    }
                    renderTable();
                    if (draft.manual_round_off && draft.round_off !== undefined && document.getElementById('summaryRoundOff')) {
                        document.getElementById('summaryRoundOff').value = draft.round_off;
                        window.__purchaseManualRoundOff = true;
                        calculateSummary();
                    }
                    showToast(`⚡ Restored unsaved modifications (${items.length} items) from previous session! <button type="button" class="btn btn-sm btn-outline-light ms-2" onclick="resetEditToOriginal()" style="padding:1px 6px;font-size:11px;">Reset to Original</button>`, 'success');
                }
            }
            return;
        }

        if (draft && (Array.isArray(draft.items) && draft.items.length > 0 || draft.invoice_number || draft.supplier_id)) {
            if (draft.supplier_id && document.getElementById('supplierSelect')) {
                document.getElementById('supplierSelect').value = draft.supplier_id;
            }
            if (draft.supplier_name && document.getElementById('supplierSearchInput')) {
                document.getElementById('supplierSearchInput').value = draft.supplier_name;
            }
            if (draft.invoice_number && document.getElementById('invoiceNumber')) {
                document.getElementById('invoiceNumber').value = draft.invoice_number;
            }
            if (draft.purchase_date && document.getElementById('purchaseDate')) {
                document.getElementById('purchaseDate').value = formatPurchaseDateDisplay(draft.purchase_date);
            }
            if (draft.discount_percentage && document.getElementById('summaryDiscountPerc')) {
                document.getElementById('summaryDiscountPerc').value = draft.discount_percentage;
            }
            if (draft.discount_amount && document.getElementById('summaryDiscount')) {
                document.getElementById('summaryDiscount').value = draft.discount_amount;
            }
            if (draft.payment_mode && document.getElementById('summaryPaymentMode')) {
                document.getElementById('summaryPaymentMode').value = draft.payment_mode;
            }
            if (Array.isArray(draft.items) && draft.items.length > 0) {
                items = draft.items;
                renderTable();
            } else {
                calculateSummary();
            }
            if (draft.manual_round_off && draft.round_off !== undefined && document.getElementById('summaryRoundOff')) {
                document.getElementById('summaryRoundOff').value = draft.round_off;
                window.__purchaseManualRoundOff = true;
                calculateSummary();
            }
            showToast('⚡ Restored unsaved purchase from previous session! <button type="button" class="btn btn-sm btn-outline-light ms-2" onclick="clearPurchaseDraftAndReset()" style="padding:1px 6px;font-size:11px;">Clear Draft</button>', 'success');
        }
    } catch (e) {}
}

window.resetEditToOriginal = function() {
    clearPurchaseDraft();
    if (window.EP_CONFIG?.editData) {
        populateEditData(window.EP_CONFIG.editData);
        showToast('Reset back to original invoice data', 'info');
    }
};

window.clearPurchaseDraftAndReset = function() {
    clearPurchaseDraft();
    items = [];
    if (document.getElementById('invoiceNumber')) document.getElementById('invoiceNumber').value = '';
    if (document.getElementById('supplierSelect')) document.getElementById('supplierSelect').value = '';
    if (document.getElementById('supplierSearchInput')) document.getElementById('supplierSearchInput').value = '';
    if (document.getElementById('summaryDiscount')) document.getElementById('summaryDiscount').value = '0';
    if (document.getElementById('summaryDiscountPerc')) document.getElementById('summaryDiscountPerc').value = '0';
    renderTable();
    showToast('Draft cleared', 'success');
};

/**
 * ══════════════════════════════════════════════════════════════════════
 * LIVE DUPLICATE INVOICE VERIFICATION
 * ══════════════════════════════════════════════════════════════════════
 */
let duplicateInvoiceExists = false;
let checkInvoiceTimeout = null;

async function checkDuplicateInvoice(showToastNotification = true) {
    const suppSelect = document.getElementById('supplierSelect');
    const suppInput = document.getElementById('supplierSearchInput');
    const invInput = document.getElementById('invoiceNumber');
    const warnBox = document.getElementById('duplicateInvoiceWarning');
    const warnText = document.getElementById('duplicateInvoiceText');
    const spinner = document.getElementById('invoiceCheckSpinner');

    if (!invInput) return;

    let supplier_id = suppSelect ? suppSelect.value : '';
    // If supplierSelect is empty but user typed or selected in searchInput, resolve it
    if (!supplier_id && suppInput && suppInput.value.trim() && suppSelect) {
        const rawText = suppInput.value.trim().toLowerCase();
        const opt = Array.from(suppSelect.options).find(o => 
            o.value && (
                o.text.toLowerCase().split(' | ')[0].trim() === rawText ||
                o.text.toLowerCase().startsWith(rawText) ||
                rawText.startsWith(o.text.toLowerCase().split(' | ')[0].trim())
            )
        );
        if (opt) {
            supplier_id = opt.value;
            suppSelect.value = opt.value;
        }
    }

    const invoice_number = invInput.value.trim();
    const editId = window.EP_CONFIG?.editData?.id || '';

    if (!invoice_number || !supplier_id) {
        duplicateInvoiceExists = false;
        if (warnBox) warnBox.classList.add('d-none');
        if (spinner) spinner.classList.add('d-none');
        invInput.classList.remove('is-invalid');
        return;
    }

    if (spinner) spinner.classList.remove('d-none');

    try {
        let url = `/purchase/check-invoice-number/?invoice_number=${encodeURIComponent(invoice_number)}`;
        if (supplier_id) url += `&supplier_id=${encodeURIComponent(supplier_id)}`;
        if (editId) url += `&invoice_id=${encodeURIComponent(editId)}`;

        const resp = await fetch(url, { silent: true });
        const res = await resp.json();

        if (res.exists) {
            duplicateInvoiceExists = true;
            const sName = res.supplier_name || 'this supplier';
            const vNum = res.voucher_number ? ` (Voucher: ${res.voucher_number})` : '';
            const pDate = res.purchase_date ? ` dated ${res.purchase_date}` : '';
            const pAmt = res.total_amount ? ` for ₹${Number(res.total_amount).toLocaleString('en-IN', {minimumFractionDigits: 2})}` : '';
            const msg = `Invoice #${res.invoice_number || invoice_number} already exists for ${sName}${vNum}${pDate}${pAmt}! Duplicate entries are not allowed.`;

            if (warnBox) {
                if (warnText) warnText.textContent = msg;
                warnBox.classList.remove('d-none');
            }
            invInput.classList.add('is-invalid');

            if (showToastNotification) {
                showToast(msg, 'error');
            }
        } else {
            duplicateInvoiceExists = false;
            if (warnBox) warnBox.classList.add('d-none');
            invInput.classList.remove('is-invalid');
        }
    } catch (err) {
        console.error('Invoice check failed:', err);
    } finally {
        if (spinner) spinner.classList.add('d-none');
    }
}
window.checkDuplicateInvoice = checkDuplicateInvoice;

function debouncedCheckDuplicateInvoice(showToastNotification = true) {
    clearTimeout(checkInvoiceTimeout);
    checkInvoiceTimeout = setTimeout(() => {
        checkDuplicateInvoice(showToastNotification);
    }, 250);
}

/**
 * ══════════════════════════════════════════════════════════════════════
 * 9. SAVE PURCHASE & ONLINE/OFFLINE ENGINE
 * ══════════════════════════════════════════════════════════════════════
 */
// Helper: Inject newly purchased batches directly into local POS memory & storage so they are immediately sellable offline!
function injectPurchasedBatchesIntoLocalPosCache(purchaseItems) {
    if (!Array.isArray(purchaseItems) || purchaseItems.length === 0) return;
    try {
        const tenantKey = (window.POS_CONFIG?.tenantId || window.CURRENT_TENANT_ID) 
            ? `ep_pos_products_cache_${window.POS_CONFIG?.tenantId || window.CURRENT_TENANT_ID}` 
            : 'ep_pos_products_cache';
        
        let posList = [];
        const raw = localStorage.getItem(tenantKey) || localStorage.getItem('ep_pos_products_cache');
        if (raw) {
            try { posList = JSON.parse(raw); } catch(e) {}
        }
        if (!Array.isArray(posList)) posList = [];

        const map = new Map();
        posList.forEach(p => map.set(String(p.id), p));

        purchaseItems.forEach(item => {
            const pId = String(item.product_id || item.id || ('offline_prod_' + Date.now()));
            const pName = item.name || item.product_name;
            const conv = parseInt(item.conversion_factor) || 1;
            const qty = (parseInt(item.quantity) || 0) + (parseInt(item.free_quantity) || 0);
            const totalUnits = qty * conv;

            let existing = map.get(pId);
            if (!existing) {
                // Try finding by name
                for (let p of map.values()) {
                    if (p.name && pName && p.name.toLowerCase() === pName.toLowerCase()) {
                        existing = p;
                        break;
                    }
                }
            }

            if (!existing) {
                existing = {
                    id: pId,
                    name: pName,
                    product_name: pName,
                    packing: item.packing || '1',
                    conversion_factor: conv,
                    tax_rate: parseFloat(item.tax_percentage) || 0,
                    schedule: item.schedule_name || '',
                    company: item.company_name || '',
                    content: item.content || item.salt || '',
                    out_of_stock: false,
                    batches: []
                };
                map.set(pId, existing);
            }

            if (!Array.isArray(existing.batches)) existing.batches = [];

            const bNum = item.batch_number || 'OFFLINE';
            const bIdx = existing.batches.findIndex(b => (b.batch_no || b.batch_number) === bNum);
            const expiryStr = item.expiry_date ? item.expiry_date.replace(/^(\d{4})-(\d{2})$/, '$2/$1').slice(-5) : 'N/A';
            const salePrice = parseFloat(item.sale_price) || parseFloat(item.mrp) || 0;
            const mrp = parseFloat(item.mrp) || 0;

            if (bIdx >= 0) {
                existing.batches[bIdx].stock = (parseInt(existing.batches[bIdx].stock) || 0) + totalUnits;
                existing.batches[bIdx].price = salePrice;
                existing.batches[bIdx].mrp_pack = mrp;
                if (expiryStr !== 'N/A') existing.batches[bIdx].expiry = expiryStr;
            } else {
                existing.batches.push({
                    batch_id: 'offline_b_' + Date.now() + '_' + Math.random().toString(36).substr(2, 4),
                    batch_no: bNum,
                    expiry: expiryStr,
                    stock: totalUnits,
                    price: salePrice,
                    mrp_pack: mrp
                });
            }
            existing.out_of_stock = false;
        });

        const merged = Array.from(map.values());
        localStorage.setItem(tenantKey, JSON.stringify(merged));
        if (tenantKey !== 'ep_pos_products_cache') {
            localStorage.setItem('ep_pos_products_cache', JSON.stringify(merged));
        }
        if (typeof window.setPosProductMemoryStore === 'function') {
            window.setPosProductMemoryStore(merged);
        }
        if (typeof localforage !== 'undefined') {
            const store = localforage.createInstance({ name: 'ep_product_cache' });
            store.setItem('pos_products', merged).catch(() => {});
            store.setItem('all_products', merged).catch(() => {});
        }
    } catch(e) {
        console.warn('[Purchase] Failed to inject purchased stock into local POS cache:', e);
    }
}
window.injectPurchasedBatchesIntoLocalPosCache = injectPurchasedBatchesIntoLocalPosCache;

async function savePurchase() {
    const supplier = document.getElementById('supplierSelect').value;
    const suppInput = document.getElementById('supplierSearchInput');
    const supplierName = suppInput ? suppInput.value.trim() : '';
    const invNo = document.getElementById('invoiceNumber').value.trim();
    const purchaseDateInput = document.getElementById('purchaseDate');
    const purchaseDate = normalizePurchaseDate(purchaseDateInput?.value);

    if (!supplier && !supplierName) return showToast('Select or enter supplier', 'error');
    if (!invNo) return showToast('Enter invoice number', 'error');
    if (!purchaseDate) {
        if (purchaseDateInput) purchaseDateInput.classList.add('is-invalid');
        showToast('Enter a valid date (e.g. 25-12-26 or 25-12-2026)', 'error');
        purchaseDateInput?.focus();
        purchaseDateInput?.select();
        return;
    }
    if (purchaseDateInput) {
        purchaseDateInput.value = formatPurchaseDateDisplay(purchaseDate);
        purchaseDateInput.classList.remove('is-invalid');
    }

    // Prevent saving duplicate invoice
    if (duplicateInvoiceExists) {
        const warnText = document.getElementById('duplicateInvoiceText')?.textContent;
        showToast(warnText || `Invoice #${invNo} already exists for this supplier!`, 'error');
        const invInput = document.getElementById('invoiceNumber');
        if (invInput) {
            invInput.focus();
            invInput.select();
        }
        return;
    }

    if (items.length === 0) return showToast('Add at least one item', 'error');

    const saveBtn = document.querySelector('.btn-complete');
    if (saveBtn) {
        saveBtn.disabled = true;
        saveBtn.classList.add('disabled');
    }
    showLoader('Saving purchase...');

    const applied_returns = [];
    document.querySelectorAll('.cn-checkbox').forEach((chk) => {
        if (chk.checked) {
            const idx = chk.dataset.idx;
            const amt = parseFloat(document.getElementById(`cn-amt-${idx}`).value) || 0;
            if (amt > 0 && availableCreditNotes[idx]) {
                applied_returns.push({
                    return_id: availableCreditNotes[idx].id,
                    amount: amt
                });
            }
        }
    });

    const parsedSupplierId = (supplier && !isNaN(parseInt(supplier))) ? parseInt(supplier) : supplier;
    const data = {
        supplier_id: parsedSupplierId,
        supplier_name: supplierName,
        invoice_number: invNo,
        purchase_date: purchaseDate,
        items: items,
        sub_total: parseFloat(document.getElementById('summarySubTotal').innerText.replace(/[^0-9.-]+/g, '')) || 0,
        tax_amount: parseFloat(document.getElementById('summaryTax').innerText.replace(/[^0-9.-]+/g, '')) || 0,
        discount_percentage: parseFloat(document.getElementById('summaryDiscountPerc').value) || 0,
        discount_amount: parseFloat(document.getElementById('summaryDiscount').value) || 0,
        payment_mode: document.getElementById('summaryPaymentMode').value || 'Cash',
        total_amount: parseFloat(document.getElementById('summaryGrandTotal').innerText.replace(/[^0-9.-]+/g, '')) || 0,
        round_off: parseFloat(document.getElementById('summaryRoundOff').value) || 0,
        applied_returns: applied_returns
    };

    const endpoint = window.location.pathname.endsWith('/') 
        ? window.location.pathname 
        : window.location.pathname + '/';

    try {
        if (!navigator.onLine && typeof OfflineSync !== 'undefined') {
            await OfflineSync.queueRequest(
                OfflineSync.purchaseStore, 
                endpoint, 
                data, 
                'Purchase saved offline! Will sync when online.'
            );
            // Immediately make these purchased batches available in POS offline
            injectPurchasedBatchesIntoLocalPosCache(data.items);
            showPurchaseConfirm({ success: true, purchase_number: 'OFF-' + Date.now() });
        } else {
            const response = await fetch(endpoint, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': getCsrfToken(),
                    'X-Requested-With': 'XMLHttpRequest'
                },
                body: JSON.stringify(data)
            });

            const result = await response.json().catch(() => ({}));

            if (response.ok && (result.success || result.status === 'success')) {
                // Update local POS cache with newly purchased batches
                injectPurchasedBatchesIntoLocalPosCache(data.items);
                if (typeof OfflineSync !== 'undefined') {
                    OfflineSync.preloadProductCache();
                }
                showPurchaseConfirm(result);
            } else if (result.queued) {
                injectPurchasedBatchesIntoLocalPosCache(data.items);
                showPurchaseConfirm({ success: true, purchase_number: 'SW-OFF-' + Date.now() });
            } else {
                showToast(result.error || 'Server error occurred', 'error');
            }
        }
    } catch (err) {
        if (typeof OfflineSync !== 'undefined') {
            await OfflineSync.queueRequest(OfflineSync.purchaseStore, endpoint, data, 'Purchase saved offline!');
            injectPurchasedBatchesIntoLocalPosCache(data.items);
            showPurchaseConfirm({ success: true, purchase_number: 'OFF-' + Date.now() });
        } else {
            showToast('Network error: ' + err.message, 'error');
        }
    } finally {
        hideLoader();
        if (saveBtn) {
            saveBtn.disabled = false;
            saveBtn.classList.remove('disabled');
        }
    }
}
window.savePurchase = savePurchase;

function showPurchaseConfirm(result) {
    let pvNum = 'OFF-' + Date.now();
    if (result && (result.purchase_number || result.voucher_number || result.id)) {
        pvNum = result.purchase_number || result.voucher_number || ('PV-' + result.id);
    }
    document.getElementById('confirmPurchaseNumber').textContent = pvNum;

    let suppName = '—';
    const suppSel = document.getElementById('supplierSelect');
    if (suppSel && suppSel.options && suppSel.selectedIndex >= 0) {
        const optionText = suppSel.options[suppSel.selectedIndex].textContent || '';
        suppName = optionText.split('|')[0].trim();
    }
    document.getElementById('confirmSupplier').textContent = suppName;
    document.getElementById('confirmInvoice').textContent = document.getElementById('invoiceNumber').value || '—';
    document.getElementById('confirmItems').textContent = (items ? items.length : 0) + ' item' + ((items && items.length !== 1) ? 's' : '');
    document.getElementById('confirmTotal').textContent = document.getElementById('summaryGrandTotal').innerText || '₹0.00';

    hideLoader();
    window.__isPurchaseSubmitting = true;
    clearPurchaseDraft();

    const modalElement = document.getElementById('purchaseConfirmModal');
    if (modalElement) {
        const modal = bootstrap.Modal.getOrCreateInstance(modalElement);
        modal.show();
    } else {
        showToast('Purchase saved successfully!', 'success');
    }
}
window.showPurchaseConfirm = showPurchaseConfirm;

/**
 * ══════════════════════════════════════════════════════════════════════
 * 10. EDIT MODAL & MASTER MODAL ACTIONS
 * ══════════════════════════════════════════════════════════════════════
 */
function openEditModal(idx) {
    const item = items[idx];
    if (!item) return;
    document.getElementById('editItemIdx').value = idx;
    document.getElementById('editItemName').value = item.name;
    document.getElementById('editItemBatch').value = item.batch_number || '';
    const exp = String(item.expiry_date || '');
    if (exp.length >= 7) {
        if (exp.substring(0, 7) === '2099-12') {
            document.getElementById('editItemExpiryMonth').value = '';
            document.getElementById('editItemExpiryYear').value = '';
        } else {
            document.getElementById('editItemExpiryMonth').value = exp.substring(5, 7);
            document.getElementById('editItemExpiryYear').value = exp.substring(0, 4);
        }
    } else {
        document.getElementById('editItemExpiryMonth').value = '';
        document.getElementById('editItemExpiryYear').value = '';
    }
    document.getElementById('editItemQty').value = item.quantity;
    document.getElementById('editItemFreeQty').value = item.free_quantity || 0;
    document.getElementById('editItemPrice').value = (item.purchase_price || 0).toFixed(2);
    document.getElementById('editItemMrp').value = (item.mrp || 0).toFixed(2);
    document.getElementById('editItemDisc').value = item.discount_percentage || 0;
    document.getElementById('editItemTax').value = item.tax_percentage || 0;
    const modal = new bootstrap.Modal(document.getElementById('editItemModal'));
    modal.show();
}
window.openEditModal = openEditModal;

function saveEditItem() {
    const idx = parseInt(document.getElementById('editItemIdx').value);
    const item = items[idx];
    if (!item) return;

    const batch = document.getElementById('editItemBatch').value.trim().toUpperCase();
    const em = document.getElementById('editItemExpiryMonth').value;
    const ey = document.getElementById('editItemExpiryYear').value;
    const qty = parseFloat(document.getElementById('editItemQty').value);
    const freeQty = parseFloat(document.getElementById('editItemFreeQty').value) || 0;
    const price = parseFloat(document.getElementById('editItemPrice').value);
    const mrp = parseFloat(document.getElementById('editItemMrp').value);
    const discPerc = parseFloat(document.getElementById('editItemDisc').value) || 0;
    const taxPerc = parseFloat(document.getElementById('editItemTax').value) || 0;

    if (!batch) { showToast('Batch number required', 'error'); return; }
    
    const expiryExempt = isExpiryExemptProduct(item);
    if ((!em || !ey || ey.length < 4) && !expiryExempt) { showToast('Valid expiry required', 'error'); return; }
    if (isNaN(qty) || qty <= 0) { showToast('Valid quantity required', 'error'); return; }
    if (isNaN(price) || price <= 0) { showToast('Valid cost price required', 'error'); return; }

    let expiry_date = '';
    if (!em || !ey) {
        expiry_date = expiryExempt ? '2099-12-01' : '';
        if (!expiry_date) { showToast('Valid expiry required', 'error'); return; }
    } else {
        expiry_date = `${ey}-${em}-01`;
    }

    const subTotal = qty * price;
    const discAmount = (subTotal * discPerc) / 100;
    const taxable = subTotal - discAmount;
    const taxAmount = Math.round(((taxable * taxPerc) / 100) * 100) / 100;
    const totalWithTax = Math.round((taxable + taxAmount) * 100) / 100;
    const totalUnits = (qty + freeQty) * (item.conversion_factor || 1);

    items[idx] = {
        ...item,
        batch_number: batch,
        expiry_date: expiry_date,
        quantity: qty,
        free_quantity: freeQty,
        total_units: totalUnits,
        purchase_price: price,
        mrp: isNaN(mrp) ? price * 1.2 : mrp,
        sale_price: (isNaN(mrp) ? price * 1.2 : mrp) / (item.conversion_factor || 1),
        discount_percentage: discPerc,
        tax_amount: taxAmount,
        total: totalWithTax
    };

    renderTable();
    bootstrap.Modal.getInstance(document.getElementById('editItemModal')).hide();
    showToast('Item updated successfully');
}
window.saveEditItem = saveEditItem;

function openEditProductModal() {
    if (!selectedProduct) { showToast('Select a product first', 'error'); return; }
    const p = selectedProduct;

    document.getElementById('editProdId').value = p.id;
    document.getElementById('editProdName').value = p.name;
    document.getElementById('editProdPacking').value = p.packing || '';
    document.getElementById('editProdConv').value = p.conversion_factor || 1;
    document.getElementById('editProdHsn').value = p.hsn_code || '';
    document.getElementById('editProdSubtitle').textContent = 'Editing: ' + p.name;
    document.getElementById('editProdFeedback').style.display = 'none';

    const taxSel = document.getElementById('editProdTax');
    let matched = false;
    Array.from(taxSel.options).forEach(opt => {
        const rate = parseFloat(opt.dataset.rate);
        if (!isNaN(rate) && rate === parseFloat(p.tax_rate)) {
            taxSel.value = opt.value;
            matched = true;
        }
    });
    if (!matched) taxSel.value = '';

    const schedSel = document.getElementById('editProdSchedule');
    schedSel.value = p.schedule_id || '';
    const compSel = document.getElementById('editProdCompany');
    compSel.value = p.company_id || '';

    bootstrap.Modal.getOrCreateInstance(document.getElementById('editProductModal')).show();
}
window.openEditProductModal = openEditProductModal;

function renderSelectedProductBanner(p) {
    updateExpiryRequirement(p);
    const infoContainer = document.getElementById('productInfo');
    if (!infoContainer) return;
    if (!p) {
        infoContainer.style.display = 'none';
        infoContainer.innerHTML = '';
        return;
    }
    const isAyurvedic = String(p.product_type_name || '').trim().toUpperCase() === 'AYURVEDIC' ||
        String(p.schedule_name || '').trim().toUpperCase() === 'AYURVEDIC';
    const ayurBadge = isAyurvedic ? '<span class="badge bg-warning text-dark ms-1"><i class="fas fa-leaf me-1"></i>Ayurvedic</span>' : '';

    infoContainer.innerHTML = `
        <div class="d-flex flex-wrap justify-content-between align-items-center gap-2 p-2" style="background: #f0fdf4; border: 1.5px solid #86efac; border-radius: 8px;">
            <div class="d-flex align-items-center gap-2 flex-wrap">
                <span class="badge bg-success" style="font-size: 0.8rem; font-weight: 600;"><i class="fas fa-check-circle me-1"></i> ${p.name}</span>
                <span class="text-dark fw-bold" style="font-size: 0.8rem;">Packing: <span class="badge bg-light text-dark border">${p.packing || 'Standard'}</span></span>
                <span class="text-dark fw-bold" style="font-size: 0.8rem;">Factor: <span class="badge bg-light text-dark border">×${p.conversion_factor || 1}</span></span>
                <span class="text-dark fw-bold" style="font-size: 0.8rem;">GST: <span class="badge bg-info text-dark">${p.tax_rate !== undefined ? p.tax_rate : 0}%</span></span>
                ${ayurBadge}
                ${p.salt ? `<span class="text-muted fst-italic" style="font-size: 0.76rem;"><i class="fas fa-flask text-warning me-1"></i>${p.salt}</span>` : ''}
            </div>
            <div class="d-flex align-items-center gap-2 ms-auto">
                <button type="button" class="btn btn-warning btn-sm py-1 px-2.5 rounded-pill fw-bold text-dark border-0 shadow-sm" style="font-size: 0.75rem;" onclick="openPreviousPurchases(${p.id}, '${(p.name||'').replace(/'/g,"\\'")}')">
                    <i class="fas fa-history me-1"></i> History
                </button>
                <button type="button" class="btn btn-outline-primary btn-sm py-1 px-2.5 rounded-pill fw-bold" style="font-size:0.75rem; background:white;" onclick="openEditProductModal()">
                    <i class="fas fa-edit me-1"></i> Edit
                </button>
            </div>
        </div>
    `;
    infoContainer.style.display = 'block';
    const taxInput = document.getElementById('itemTax');
    if (taxInput && p.tax_rate !== undefined && p.tax_rate !== null) {
        taxInput.value = p.tax_rate;
    }
    updateUnitPreview();
    updateItemTotal();
}
window.renderSelectedProductBanner = renderSelectedProductBanner;

async function saveEditProduct() {
    const id = document.getElementById('editProdId').value;
    if (!id) return;

    const packing = document.getElementById('editProdPacking').value.trim();
    const conv = parseFloat(document.getElementById('editProdConv').value) || 1;
    const taxId = document.getElementById('editProdTax').value || null;
    const schedId = document.getElementById('editProdSchedule').value || null;
    const compId = document.getElementById('editProdCompany').value || null;
    const hsn = document.getElementById('editProdHsn').value.trim() || null;

    const taxSel = document.getElementById('editProdTax');
    const selOpt = taxSel.options[taxSel.selectedIndex];
    const newTaxRate = selOpt && selOpt.dataset.rate ? parseFloat(selOpt.dataset.rate) : (selectedProduct ? parseFloat(selectedProduct.tax_rate || 0) : 0);

    const saveBtn = document.getElementById('editProdSaveBtn');
    saveBtn.disabled = true;
    saveBtn.innerHTML = '<i class="fas fa-spinner fa-spin me-1"></i> Saving...';

    const feedback = document.getElementById('editProdFeedback');

    try {
        const resp = await fetch(`/api/products/quick-add/${id}/`, {
            method: 'PATCH',
            headers: { 
                'Content-Type': 'application/json', 
                'X-CSRFToken': getCsrfToken(),
                'X-Requested-With': 'XMLHttpRequest'
            },
            body: JSON.stringify({
                packing,
                conversion_factor: conv,
                tax_id: taxId,
                schedule_id: schedId,
                company_id: compId,
                hsn_code: hsn,
            })
        });
        const res = await resp.json();

        if (!resp.ok || !res.success) {
            feedback.className = 'alert alert-danger py-2';
            feedback.innerHTML = '<i class="fas fa-exclamation-circle me-1"></i>' + (res.error || 'Could not update product');
            feedback.style.display = 'block';
        } else {
            // Update active selectedProduct state immediately
            if (selectedProduct && selectedProduct.id == id) {
                selectedProduct.packing = packing;
                selectedProduct.conversion_factor = conv;
                selectedProduct.hsn_code = hsn;
                selectedProduct.tax_rate = newTaxRate;
                if (schedId) {
                    selectedProduct.schedule_id = schedId;
                    const schedSel = document.getElementById('editProdSchedule');
                    selectedProduct.schedule_name = schedSel.options[schedSel.selectedIndex]?.text || '';
                }
                if (compId) selectedProduct.company_id = compId;

                // Re-render the banner and update input fields immediately
                renderSelectedProductBanner(selectedProduct);
            }

            // Recalculate any items already added to the bill
            let recalcCount = 0;
            items.forEach(item => {
                if (item.product_id == id) {
                    item.packing = packing;
                    item.conversion_factor = conv;
                    item.hsn_code = hsn;
                    item.total_units = (item.quantity + (item.free_quantity || 0)) * conv;
                    item.sale_price = (item.mrp || (item.purchase_price * 1.2)) / conv;
                    if (newTaxRate !== null && newTaxRate !== undefined) {
                        const subTotal = item.quantity * item.purchase_price;
                        const discAmount = (subTotal * (item.discount_percentage || 0)) / 100;
                        const taxable = subTotal - discAmount;
                        item.tax_percentage = newTaxRate;
                        item.tax_amount = Math.round(((taxable * newTaxRate) / 100) * 100) / 100;
                        item.total = Math.round((taxable + item.tax_amount) * 100) / 100;
                    }
                    recalcCount++;
                }
            });
            if (recalcCount > 0) renderTable();

            // Update localforage cache if present
            if (typeof localforage !== 'undefined') {
                try {
                    const store = localforage.createInstance({ name: 'ep_product_cache' });
                    const cached = await store.getItem('master_products');
                    if (Array.isArray(cached)) {
                        const match = cached.find(x => x.id == id);
                        if (match) {
                            match.packing = packing;
                            match.conversion_factor = conv;
                            match.tax_rate = newTaxRate;
                            match.hsn_code = hsn;
                            await store.setItem('master_products', cached);
                        }
                    }
                } catch(e) {}
            }

            showToast(`"${selectedProduct ? selectedProduct.name : 'Product'}" updated instantly!`, 'success');
            bootstrap.Modal.getInstance(document.getElementById('editProductModal')).hide();
        }
    } catch (err) {
        feedback.className = 'alert alert-danger py-2';
        feedback.innerHTML = '<i class="fas fa-exclamation-circle me-1"></i>' + err.message;
        feedback.style.display = 'block';
    } finally {
        saveBtn.disabled = false;
        saveBtn.innerHTML = '<i class="fas fa-save me-1"></i> Save & Apply';
    }
}
window.saveEditProduct = saveEditProduct;

window.saveSupplier = async function() {
    const name = document.getElementById('supplierName').value.trim();
    if (!name) return showToast('Supplier name is required', 'error');

    const phone = document.getElementById('supplierPhone').value.trim();
    const dl_number = document.getElementById('supplierDl').value.trim();
    const gst_number = document.getElementById('supplierGst').value.trim();
    const address = document.getElementById('supplierAddress').value.trim();

    const handleOfflineSupplier = async () => {
        const offlineId = 'offline_supp_' + Date.now();
        const suppObj = {
            id: offlineId,
            name: name,
            phone: phone,
            dl_number: dl_number,
            gst_number: gst_number,
            address: address,
            is_offline: true
        };

        if (typeof OfflineSync !== 'undefined') {
            await OfflineSync.queueRequest(
                OfflineSync.masterStore,
                '/type/drug-supplier/',
                suppObj,
                `Supplier "${name}" saved locally (Offline mode ✓)`
            );
        }

        const supplierSelect = document.getElementById('supplierSelect');
        if (supplierSelect) {
            const option = document.createElement('option');
            option.value = offlineId;
            option.text = name + (address ? ' | ' + address : '');
            supplierSelect.appendChild(option);
            supplierSelect.value = offlineId;
            supplierSelect.dispatchEvent(new Event('change'));
        }

        const si = document.getElementById('supplierSearchInput');
        if (si) si.value = name;

        try {
            const raw = localStorage.getItem('ep_suppliers_cache');
            let list = raw ? JSON.parse(raw) : [];
            list.push(suppObj);
            localStorage.setItem('ep_suppliers_cache', JSON.stringify(list));
        } catch(e) {}

        ['supplierName', 'supplierPhone', 'supplierAddress', 'supplierGst', 'supplierDl'].forEach(id => document.getElementById(id).value = '');
        bootstrap.Modal.getOrCreateInstance(document.getElementById('supplierModal')).hide();
        showToast(`Supplier "${name}" added locally (Offline ✓)`);
    };

    if (!navigator.onLine) {
        await handleOfflineSupplier();
        return;
    }

    try {
        const payload = new URLSearchParams();
        payload.append('name', name);
        payload.append('phone', phone);
        payload.append('dl_number', dl_number);
        payload.append('gst_number', gst_number);
        payload.append('address', address);

        const resp = await fetch('/type/drug-supplier/', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/x-www-form-urlencoded',
                'X-CSRFToken': getCsrfToken(),
                'X-Requested-With': 'XMLHttpRequest'
            },
            body: payload.toString()
        });
        const res = await resp.json().catch(() => ({}));
        if (!res.success) {
            return showToast('Error: ' + (res.error || 'Could not save supplier'), 'error');
        }

        const supplierSelect = document.getElementById('supplierSelect');
        if (supplierSelect) {
            const option = document.createElement('option');
            option.value = res.id;
            option.text = res.name + (address ? ' | ' + address : '');
            supplierSelect.appendChild(option);
            supplierSelect.value = res.id;
            supplierSelect.dispatchEvent(new Event('change'));
        }
        
        const si = document.getElementById('supplierSearchInput');
        if (si) si.value = res.name;

        try {
            const raw = localStorage.getItem('ep_suppliers_cache');
            let list = raw ? JSON.parse(raw) : [];
            list.push({ id: res.id, name: res.name, address: address });
            localStorage.setItem('ep_suppliers_cache', JSON.stringify(list));
        } catch(e) {}

        ['supplierName', 'supplierPhone', 'supplierAddress', 'supplierGst', 'supplierDl'].forEach(id => document.getElementById(id).value = '');
        bootstrap.Modal.getOrCreateInstance(document.getElementById('supplierModal')).hide();
        showToast(`Supplier "${res.name}" added`);
    } catch (err) {
        console.warn('Network error saving supplier, using offline fallback:', err);
        await handleOfflineSupplier();
    }
};

window.saveQuickProduct = async function(isOcrMode) {
    const name = document.getElementById('quickName').value.trim();
    if (!name) return showToast('Medicine name is required', 'error');

    const packing = document.getElementById('quickPacking').value.trim() || '1';
    const conv = parseInt(document.getElementById('quickConv').value) || 1;
    const type_id = document.getElementById('quickType').value || null;
    const typeSelect = document.getElementById('quickType');
    const productTypeName = type_id && typeSelect.selectedIndex >= 0
        ? typeSelect.options[typeSelect.selectedIndex].text
        : '';
    const tax_id = document.getElementById('quickTax').value || null;
    const schedule_id = document.getElementById('quickSchedule').value || null;
    const company_id = document.getElementById('quickCompany').value || null;
    const content_id = document.getElementById('quickContent').value || null;
    const hsn_code = document.getElementById('quickHsn').value.trim() || null;

    // Get Tax Rate value
    const taxSelect = document.getElementById('quickTax');
    let taxRate = 0;
    if (taxSelect && taxSelect.selectedIndex >= 0) {
        const selectedTaxOption = taxSelect.options[taxSelect.selectedIndex];
        if (selectedTaxOption && selectedTaxOption.dataset && selectedTaxOption.dataset.rate) {
            taxRate = parseFloat(selectedTaxOption.dataset.rate) || 0;
        } else if (selectedTaxOption && selectedTaxOption.text) {
            const m = selectedTaxOption.text.match(/(\d+(\.\d+)?)/);
            if (m) taxRate = parseFloat(m[1]) || 0;
        }
    }

    const schedSelect = document.getElementById('quickSchedule');
    const scheduleName = (schedSelect && schedSelect.selectedIndex >= 0) ? schedSelect.options[schedSelect.selectedIndex].text : '';

    const compSelect = document.getElementById('quickCompany');
    const companyName = (compSelect && compSelect.selectedIndex >= 0) ? compSelect.options[compSelect.selectedIndex].text : '';

    const data = {
        name: name,
        packing: packing,
        conversion_factor: conv,
        type_id: type_id,
        type_name: productTypeName,
        tax_id: tax_id,
        schedule_id: schedule_id,
        company_id: company_id,
        content_id: content_id,
        hsn_code: hsn_code,
    };

    const clearQuickAddForm = () => {
        const modalEl = document.getElementById('quickAddModal');
        if (modalEl) {
            const instance = bootstrap.Modal.getInstance(modalEl) || bootstrap.Modal.getOrCreateInstance(modalEl);
            instance.hide();
        }
        ['quickName', 'quickPacking', 'quickHsn'].forEach(id => {
            const el = document.getElementById(id);
            if (el) el.value = '';
        });
        const convEl = document.getElementById('quickConv');
        if (convEl) convEl.value = 1;
        ['quickTax', 'quickSchedule', 'quickContent', 'quickCompany', 'quickType'].forEach(id => {
            const el = document.getElementById(id);
            if (el) el.value = '';
            typeof qsClear === 'function' && qsClear(id);
        });
    };

    const applySelectedProductToPurchase = (prod) => {
        selectedProduct = prod;
        const searchInput = document.getElementById('productSearch');
        if (searchInput) searchInput.value = prod.name;
        
        renderSelectedProductBanner(prod);
        
        const searchResultsDiv = document.getElementById('searchResults');
        if (searchResultsDiv) {
            searchResultsDiv.style.display = 'none';
            searchResultsDiv.classList.remove('open');
        }
        const suggestionsDiv = document.getElementById('batchSuggestions');
        if (suggestionsDiv) {
            suggestionsDiv.innerHTML = '';
            suggestionsDiv.classList.remove('show');
        }
        if (prod.id && typeof prod.id === 'number') {
            fetchBatchHistory(prod.id);
            loadInlinePreviousPurchases(prod.id, prod.name);
        }
        const batchInput = document.getElementById('itemBatch');
        if (batchInput) {
            batchInput.focus();
            batchInput.select();
        }
    };

    // Offline Handler
    const handleSaveOffline = async () => {
        const offlineId = 'offline_prod_' + Date.now();
        const offlineProd = {
            id: offlineId,
            name: name,
            product_name: name,
            packing: packing,
            product_packing: packing,
            conversion_factor: conv,
            product_type_name: productTypeName,
            tax_rate: taxRate,
            tax_id: tax_id,
            schedule_id: schedule_id,
            schedule_name: scheduleName,
            company_id: company_id,
            company_name: companyName,
            content_id: content_id,
            hsn_code: hsn_code,
            is_offline: true,
            batches: []
        };

        if (typeof OfflineSync !== 'undefined') {
            await OfflineSync.cacheNewProduct(offlineProd);
            await OfflineSync.queueRequest(
                OfflineSync.masterStore,
                '/api/products/quick-add/',
                data,
                `Medicine "${name}" saved locally (Offline mode ✓)`
            );
        }

        if (typeof addProductToPurchaseMemoryStore === 'function') {
            addProductToPurchaseMemoryStore(offlineProd);
        }

        clearQuickAddForm();
        showToast(`Medicine "${name}" added locally (Offline ✓)`);

        if (!isOcrMode) {
            applySelectedProductToPurchase(offlineProd);
        } else if (typeof window.onQuickProductSavedOCR === 'function') {
            window.onQuickProductSavedOCR(offlineProd);
        } else if (typeof onQuickProductSavedOCR === 'function') {
            onQuickProductSavedOCR(offlineProd);
        }
    };

    // If device is offline, directly save locally
    if (!navigator.onLine) {
        await handleSaveOffline();
        return;
    }

    // When online, attempt server POST with automatic offline fallback on network failure
    try {
        const resp = await fetch('/api/products/quick-add/', {
            method: 'POST',
            headers: { 
                'Content-Type': 'application/json', 
                'X-CSRFToken': getCsrfToken(),
                'X-Requested-With': 'XMLHttpRequest'
            },
            body: JSON.stringify(data)
        });

        const res = await resp.json().catch(() => ({}));
        if (resp.ok && res.success) {
            const onlineProd = {
                id: res.id,
                name: res.name || name,
                product_name: res.name || name,
                packing: packing,
                product_packing: packing,
                conversion_factor: conv,
                product_type_name: res.product_type_name || productTypeName,
                tax_rate: res.tax_rate !== undefined && res.tax_rate !== null ? parseFloat(res.tax_rate) : taxRate,
                tax_id: tax_id,
                schedule_id: schedule_id,
                schedule_name: scheduleName,
                company_id: company_id,
                company_name: companyName,
                content_id: content_id,
                hsn_code: hsn_code,
                batches: []
            };

            if (typeof OfflineSync !== 'undefined') {
                OfflineSync.cacheNewProduct(onlineProd);
            }

            if (typeof addProductToPurchaseMemoryStore === 'function') {
                addProductToPurchaseMemoryStore(onlineProd);
            }

            clearQuickAddForm();
            showToast(`Medicine "${res.name || name}" added successfully`);

            if (!isOcrMode) {
                applySelectedProductToPurchase(onlineProd);
            } else if (typeof window.onQuickProductSavedOCR === 'function') {
                window.onQuickProductSavedOCR(onlineProd);
            } else if (typeof onQuickProductSavedOCR === 'function') {
                onQuickProductSavedOCR(onlineProd);
            }
        } else {
            showToast('Error: ' + (res.error || 'Could not save medicine'), 'error');
        }
    } catch (err) {
        // Fallback to offline storage if network fails
        console.warn('Network request failed for quick-add, saving offline:', err);
        await handleSaveOffline();
    }
};

window.handleSaveProduct = function() {
    if (window._ocrQuickAddMode) {
        document.getElementById('quickName').readOnly = false;
        document.getElementById('quickName').classList.remove('bg-light');
        saveQuickProduct(true);
        return;
    }
    if (typeof pendingMissingProducts !== 'undefined' && pendingMissingProducts && pendingMissingProducts.length > 0 && typeof saveProductFromCsv === 'function') {
        saveProductFromCsv();
    } else {
        document.getElementById('quickName').readOnly = false;
        document.getElementById('quickName').classList.remove('bg-light');
        saveQuickProduct(false);
    }
};
window.handleSaveQuickProduct = window.handleSaveProduct;

/**
 * ══════════════════════════════════════════════════════════════════════
 * 11. DOM INITIALIZATION & EVENT BINDINGS
 * ══════════════════════════════════════════════════════════════════════
 */
document.addEventListener('DOMContentLoaded', function() {
    attachPurchaseDateFormatter(document.getElementById('purchaseDate'));
    ['quickType', 'quickTax', 'quickSchedule', 'quickContent', 'quickCompany'].forEach(initQuickSelect);

    const searchInput = document.getElementById('productSearch');
    const searchResultsDiv = document.getElementById('searchResults');
    const batchInput = document.getElementById('itemBatch');
    const suggestionsDiv = document.getElementById('batchSuggestions');
    const supplierSelect = document.getElementById('supplierSelect');
    const expiryFormat = window.EP_CONFIG?.expiryFormat || 'text';

    // Supplier searchable dropdown
    (function() {
        const searchInput = document.getElementById('supplierSearchInput');
        const dropdown = document.getElementById('supplierDropdown');
        if (!searchInput || !dropdown) return;
        let supplierActiveIdx = -1;
        let filteredOptions = [];

        function getSupplierOptions() {
            const selectOptions = Array.from(supplierSelect.options)
                .filter(o => o.value !== '')
                .map(o => ({ value: o.value, text: o.text }));

            // Also load any offline cached suppliers from localStorage
            try {
                const raw = localStorage.getItem('ep_suppliers_cache');
                if (raw) {
                    const localSupps = JSON.parse(raw);
                    if (Array.isArray(localSupps)) {
                        localSupps.forEach(ls => {
                            if (!selectOptions.some(so => String(so.value) === String(ls.id) || so.text.toLowerCase().startsWith(ls.name.toLowerCase()))) {
                                selectOptions.push({
                                    value: ls.id,
                                    text: ls.name + (ls.address ? ' | ' + ls.address : '')
                                });
                            }
                        });
                    }
                }
            } catch (e) {}
            return selectOptions;
        }

        function selectSupplier(opt) {
            if (opt.value === 'ADD_NEW') {
                dropdown.style.display = 'none';
                supplierActiveIdx = -1;
                document.getElementById('supplierName').value = searchInput.value.trim();
                ['supplierPhone', 'supplierAddress', 'supplierGst', 'supplierDl'].forEach(id => {
                    const el = document.getElementById(id);
                    if (el) el.value = '';
                });
                bootstrap.Modal.getOrCreateInstance(document.getElementById('supplierModal')).show();
                return;
            }
            // Ensure option exists in hidden select
            let optExists = Array.from(supplierSelect.options).some(o => String(o.value) === String(opt.value));
            if (!optExists) {
                const newOpt = document.createElement('option');
                newOpt.value = opt.value;
                newOpt.text = opt.text;
                supplierSelect.appendChild(newOpt);
            }
            supplierSelect.value = opt.value;
            supplierSelect.dispatchEvent(new Event('change'));
            searchInput.value = opt.text.split(' | ')[0];
            dropdown.style.display = 'none';
            supplierActiveIdx = -1;
            setTimeout(() => {
                const invEl = document.getElementById('invoiceNumber');
                if (invEl) { invEl.focus(); invEl.select(); }
            }, 50);
        }

        function updateSupplierHighlight() {
            const itemEls = dropdown.querySelectorAll('.supplier-item');
            itemEls.forEach((el, i) => {
                if (i === supplierActiveIdx) {
                    el.classList.add('supplier-item-active');
                    el.style.backgroundColor = '#ede9fe';
                    el.style.borderLeftColor = 'var(--brand)';
                    el.scrollIntoView({ block: 'nearest' });
                } else {
                    el.classList.remove('supplier-item-active');
                    el.style.backgroundColor = '';
                    el.style.borderLeftColor = 'transparent';
                }
            });
        }

        function renderDropdown(filtered) {
            filteredOptions = [...filtered];
            const q = searchInput.value.trim();
            const addNewOpt = { value: 'ADD_NEW', text: q ? `+ Add "${q}" as new supplier` : '+ Add New Supplier' };
            filteredOptions.push(addNewOpt);
            dropdown.innerHTML = '';
            
            if (filtered.length === 0 && q) {
                const noFoundDiv = document.createElement('div');
                noFoundDiv.style.cssText = 'padding:10px 14px; color:#888; font-size:0.85rem;';
                noFoundDiv.innerHTML = '<i class="fas fa-search me-1"></i> No suppliers found';
                dropdown.appendChild(noFoundDiv);
            }
            
            filtered.forEach((opt, i) => {
                const div = document.createElement('div');
                div.className = 'supplier-item';
                div.style.cssText = 'padding:9px 14px; font-size:0.88rem; cursor:pointer; border-left:3px solid transparent; transition:all 0.15s;';
                const name = opt.text.split(' | ')[0];
                const addr = opt.text.split(' | ')[1] || '';
                div.innerHTML = `<div style="font-weight:600;">${name}</div>${addr ? `<div style="font-size:0.75rem;color:#888;">${addr}</div>` : ''}`;
                div.addEventListener('mouseover', () => { supplierActiveIdx = i; updateSupplierHighlight(); });
                div.addEventListener('mousedown', (e) => { e.preventDefault(); selectSupplier(opt); });
                dropdown.appendChild(div);
            });
            
            const addNewDiv = document.createElement('div');
            addNewDiv.className = 'supplier-item';
            addNewDiv.style.cssText = 'padding:9px 14px; font-size:0.88rem; cursor:pointer; border-left:3px solid transparent; transition:all 0.15s; font-weight:bold; color:var(--brand); border-top:1px solid #e5e7eb;';
            addNewDiv.textContent = addNewOpt.text;
            const addNewIdx = filtered.length;
            addNewDiv.addEventListener('mouseover', () => { supplierActiveIdx = addNewIdx; updateSupplierHighlight(); });
            addNewDiv.addEventListener('mousedown', (e) => { e.preventDefault(); selectSupplier(addNewOpt); });
            dropdown.appendChild(addNewDiv);
            
            supplierActiveIdx = filteredOptions.length > 0 ? 0 : -1;
            updateSupplierHighlight();
            dropdown.style.display = 'block';
        }

        function syncSupplierFromInput() {
            const q = searchInput.value.toLowerCase().trim();
            if (!q) {
                if (supplierSelect.value !== '') {
                    supplierSelect.value = '';
                    supplierSelect.dispatchEvent(new Event('change'));
                }
                return;
            }
            const opts = getSupplierOptions();
            const exactOrPrefix = opts.find(o => 
                o.text.toLowerCase().split(' | ')[0].trim() === q ||
                o.text.toLowerCase().startsWith(q) ||
                q.startsWith(o.text.toLowerCase().split(' | ')[0].trim())
            );
            if (exactOrPrefix && supplierSelect.value !== exactOrPrefix.value) {
                supplierSelect.value = exactOrPrefix.value;
                supplierSelect.dispatchEvent(new Event('change'));
            }
        }

        searchInput.addEventListener('input', function() {
            const q = this.value.toLowerCase().trim();
            if (!q) { dropdown.style.display = 'none'; supplierSelect.value = ''; return; }
            syncSupplierFromInput();
            renderDropdown(getSupplierOptions().filter(o => o.text.toLowerCase().includes(q)));
        });

        searchInput.addEventListener('blur', function() {
            syncSupplierFromInput();
            debouncedCheckDuplicateInvoice(true);
        });

        searchInput.addEventListener('focus', function() {
            const q = this.value.toLowerCase().trim();
            renderDropdown(q ? getSupplierOptions().filter(o => o.text.toLowerCase().includes(q)) : getSupplierOptions());
        });

        searchInput.addEventListener('keydown', function(e) {
            const itemEls = dropdown.querySelectorAll('.supplier-item');
            if (dropdown.style.display === 'none' || itemEls.length === 0) {
                if (e.key === 'ArrowDown' || e.key === 'Enter') {
                    e.preventDefault();
                    const q = searchInput.value.toLowerCase().trim();
                    renderDropdown(q ? getSupplierOptions().filter(o => o.text.toLowerCase().includes(q)) : getSupplierOptions());
                }
                return;
            }
            if (e.key === 'ArrowDown') {
                e.preventDefault();
                supplierActiveIdx = Math.min(supplierActiveIdx + 1, itemEls.length - 1);
                updateSupplierHighlight();
            } else if (e.key === 'ArrowUp') {
                e.preventDefault();
                supplierActiveIdx = Math.max(supplierActiveIdx - 1, 0);
                updateSupplierHighlight();
            } else if (e.key === 'Enter' || e.key === 'Tab') {
                if (supplierActiveIdx >= 0 && filteredOptions[supplierActiveIdx]) {
                    e.preventDefault();
                    selectSupplier(filteredOptions[supplierActiveIdx]);
                }
            } else if (e.key === 'Escape') {
                dropdown.style.display = 'none';
                supplierActiveIdx = -1;
            }
        });

        document.addEventListener('click', function(e) {
            if (!document.getElementById('supplierSearchWrap')?.contains(e.target)) {
                dropdown.style.display = 'none';
            }
        });

        if (supplierSelect.value) {
            const sel = supplierSelect.options[supplierSelect.selectedIndex];
            if (sel) searchInput.value = sel.text.split(' | ')[0];
        }
    })();

    // Supplier credit notes
    supplierSelect.addEventListener('change', async function() {
        const sid = this.value;
        const cnSection = document.getElementById('creditNotesSection');
        const cnList = document.getElementById('creditNotesList');
        cnList.innerHTML = '';
        availableCreditNotes = [];
        calculateSummary();
        
        if (!sid) {
            cnSection.classList.add('d-none');
            return;
        }
        try {
            const resp = await fetch(`/api/supplier-unadjusted-returns/?supplier_id=${sid}`);
            const data = await resp.json();
            if (data.length > 0) {
                availableCreditNotes = data;
                data.forEach((note, idx) => {
                    cnList.innerHTML += `
                        <div class="d-flex justify-content-between align-items-center mb-1 small border-bottom pb-1">
                            <div>
                                <input type="checkbox" class="cn-checkbox form-check-input me-1" data-idx="${idx}" onchange="toggleCreditNote(${idx}, this.checked)">
                                <strong>${note.reference}</strong> (${note.return_date})
                                <div class="text-muted" style="font-size:0.65rem">Bal: ₹${note.balance.toFixed(2)}</div>
                            </div>
                            <div>
                                <input type="number" id="cn-amt-${idx}" class="form-control form-control-sm text-end cn-amt-input" style="width: 80px;" disabled value="0" max="${note.balance}" oninput="updateCreditNoteAmt(${idx}, this.value)">
                            </div>
                        </div>
                    `;
                });
                cnSection.classList.remove('d-none');
            } else {
                cnSection.classList.add('d-none');
            }
        } catch(e) {}
    });

    // Product search results rendering
    function renderPurchaseSearchResults(data) {
        searchResultsDiv.innerHTML = '';
        searchSelectedIndex = data.length > 0 ? 0 : -1;
        if (data.length === 0) {
            searchResultsDiv.innerHTML = `<div class="search-item p-3 text-muted text-center"><i class="fas fa-search me-1"></i> No matching medicines found</div>`;
        } else {
            data.forEach(p => {
                const btn = document.createElement('button');
                btn.className = 'search-item d-flex justify-content-between align-items-center w-100 px-3 py-2 border-0 bg-transparent text-start';
                btn.style.outline = 'none';
                btn.innerHTML = `
                    <div style="min-width: 0; flex-grow: 1; padding-right: 14px; text-align: left;">
                        <div class="d-flex align-items-center gap-2 flex-wrap">
                            <span style="font-size: 0.92rem; font-weight: 700; color: #0f172a; line-height: 1.3;">${p.name}</span>
                            ${p.company_name ? `<span class="badge bg-light text-secondary border" style="font-size:0.7rem; font-weight:500;">${p.company_name}</span>` : ''}
                        </div>
                        ${p.salt ? `<div style="font-size: 0.76rem; color: #d97706; font-weight: 500; margin-top: 2px;"><i class="fas fa-flask me-1 text-muted"></i>${p.salt}</div>` : ''}
                        <div style="font-size: 0.74rem; color: #64748b; margin-top: 2px;">
                            <span class="me-3"><i class="fas fa-box me-1"></i>Packing: <strong>${p.packing || 'Standard'}</strong></span>
                            <span><i class="fas fa-calculator me-1"></i>Conv: <strong>×${p.conversion_factor}</strong></span>
                        </div>
                    </div>
                    <div class="text-end flex-shrink-0">
                        <span style="background: #e0f2fe; color: #0369a1; border: 1px solid #bae6fd; font-size: 0.75rem; border-radius: 6px; padding: 4px 8px; font-weight: 700; white-space: nowrap;">${p.tax_rate}% GST</span>
                    </div>
                `;
                btn.onclick = () => {
                    selectedProduct = p;
                    searchInput.value = p.name;
                    renderSelectedProductBanner(p);
                    searchResultsDiv.style.display = 'none';
                    searchResultsDiv.classList.remove('open');
                    window._autoFilledBatchKey = null;
                    if (suggestionsDiv) {
                        suggestionsDiv.innerHTML = '';
                        suggestionsDiv.classList.remove('show');
                    }
                    if (p.id) fetchBatchHistory(p.id);
                    loadInlinePreviousPurchases(p.id, p.name);
                    document.getElementById('itemBatch').focus();
                };
                searchResultsDiv.appendChild(btn);
            });
        }
        searchResultsDiv.classList.add('open');
        searchResultsDiv.style.display = 'block';
        if (searchSelectedIndex >= 0) updateSearchSelection();
    }

    // In-memory Master Products Store for 0ms Instant Offline & Online Search
    let _purchaseMasterMemoryStore = [];
    let _purchaseSearchDebounceTimer = null;

    function getTenantKey(baseKey) {
        const tId = window.CURRENT_TENANT_ID || document.querySelector('meta[name="tenant-id"]')?.getAttribute('content') || '';
        return tId ? `${baseKey}_${tId}` : baseKey;
    }

    function setPurchaseMasterMemoryStore(products) {
        if (!Array.isArray(products)) return;
        _purchaseMasterMemoryStore = products.map(p => {
            const item = { ...p };
            item._searchIndex = `${item.name || item.product_name || ''} ${item.salt || item.content || ''} ${item.company_name || item.company || ''} ${item.hsn_code || ''}`.toLowerCase();
            return item;
        });
        window._purchaseMasterMemoryStore = _purchaseMasterMemoryStore;
    }
    window.setPurchaseMasterMemoryStore = setPurchaseMasterMemoryStore;

    function addProductToPurchaseMemoryStore(p) {
        if (!p) return;
        const item = { ...p };
        item._searchIndex = `${item.name || item.product_name || ''} ${item.salt || item.content || ''} ${item.company_name || item.company || ''} ${item.hsn_code || ''}`.toLowerCase();
        _purchaseMasterMemoryStore.unshift(item);
    }
    window.addProductToPurchaseMemoryStore = addProductToPurchaseMemoryStore;

    function loadPurchaseMasterMemoryStoreFromStorage() {
        try {
            const key = getTenantKey('ep_master_products_cache');
            let raw = localStorage.getItem(key) || localStorage.getItem('ep_master_products_cache');
            if (raw) {
                const parsed = JSON.parse(raw);
                if (Array.isArray(parsed) && parsed.length > 0) {
                    setPurchaseMasterMemoryStore(parsed);
                    return true;
                }
            }
        } catch(e) {}
        return false;
    }
    loadPurchaseMasterMemoryStoreFromStorage();

    function searchInMemoryMasterProducts(query, maxLimit = 40) {
        if (!_purchaseMasterMemoryStore || _purchaseMasterMemoryStore.length === 0) return [];
        const clean = (query || '').toLowerCase().trim();
        if (!clean) return _purchaseMasterMemoryStore.slice(0, maxLimit);

        const terms = clean.split(/\s+/).filter(Boolean);
        const matches = [];

        for (let i = 0; i < _purchaseMasterMemoryStore.length; i++) {
            const prod = _purchaseMasterMemoryStore[i];
            const idx = prod._searchIndex;
            let allMatch = true;
            for (let t = 0; t < terms.length; t++) {
                if (idx.indexOf(terms[t]) === -1) {
                    allMatch = false;
                    break;
                }
            }
            if (allMatch) {
                matches.push(prod);
                if (matches.length >= maxLimit * 2) break;
            }
        }

        matches.sort((a, b) => {
            const aName = (a.name || a.product_name || '').toLowerCase();
            const bName = (b.name || b.product_name || '').toLowerCase();
            const aStarts = aName.startsWith(clean) ? 1 : 0;
            const bStarts = bName.startsWith(clean) ? 1 : 0;
            if (aStarts !== bStarts) return bStarts - aStarts;
            return aName.localeCompare(bName);
        });

        return matches.slice(0, maxLimit);
    }

    async function showDefaultProductsPurchase() {
        try {
            if (_purchaseMasterMemoryStore && _purchaseMasterMemoryStore.length > 0) {
                renderPurchaseSearchResults(_purchaseMasterMemoryStore.slice(0, 40));
            } else {
                if (typeof OfflineSync !== 'undefined') {
                    const store = localforage.createInstance({ name: 'ep_product_cache' });
                    const products = await store.getItem('master_products') || [];
                    if (products.length > 0) {
                        setPurchaseMasterMemoryStore(products);
                        renderPurchaseSearchResults(_purchaseMasterMemoryStore.slice(0, 40));
                    }
                }
            }

            // Sync master products in background if online
            if (navigator.onLine) {
                fetch('/api/products/master-search/?limit=5000&nocache=1')
                    .then(r => r.json())
                    .then(products => {
                        if (Array.isArray(products) && products.length > 0) {
                            setPurchaseMasterMemoryStore(products);
                            try {
                                localStorage.setItem(getTenantKey('ep_master_products_cache'), JSON.stringify(products.slice(0, 2500)));
                                localStorage.setItem('ep_master_products_cache', JSON.stringify(products.slice(0, 2500)));
                            } catch(e) {}
                            if (searchInput.value.trim().length === 0) {
                                renderPurchaseSearchResults(_purchaseMasterMemoryStore.slice(0, 40));
                            }
                        }
                    }).catch(() => {});
            }
        } catch (err) {}
    }

    searchInput.addEventListener('input', (e) => {
        const query = e.target.value.trim();
        if (query.length < 1) { 
            clearTimeout(_purchaseSearchDebounceTimer);
            showDefaultProductsPurchase(); 
            return; 
        }

        const lowerQuery = query.toLowerCase();

        // 1. INSTANT LOCAL SEARCH (0ms - Sub-millisecond response from RAM/LocalStorage)
        const localMatches = searchInMemoryMasterProducts(query, 40);
        if (localMatches && localMatches.length > 0) {
            renderPurchaseSearchResults(localMatches);
        }

        // 2. Offline Mode: in-memory search is final
        if (!navigator.onLine) {
            clearTimeout(_purchaseSearchDebounceTimer);
            if (!localMatches || localMatches.length === 0) {
                if (typeof OfflineSync !== 'undefined') {
                    OfflineSync.searchOfflineProducts(query, 'master').then(res => {
                        if (res && res.length > 0) renderPurchaseSearchResults(res);
                        else {
                            searchResultsDiv.innerHTML = `<div class="search-item p-3 text-muted text-center"><i class="fas fa-search me-1"></i> No matching medicines found offline</div>`;
                            searchResultsDiv.classList.add('open');
                            searchResultsDiv.style.display = 'block';
                        }
                    }).catch(() => {});
                }
            }
            return;
        }

        // 3. Online Mode: Background debounce (200ms) to check server for any newly created products
        clearTimeout(_purchaseSearchDebounceTimer);
        _purchaseSearchDebounceTimer = setTimeout(async () => {
            try {
                const resp = await fetch(`/api/products/master-search/?q=${encodeURIComponent(query)}&limit=40`);
                if (resp.ok) {
                    const data = await resp.json();
                    if (Array.isArray(data) && data.length > 0) {
                        data.forEach(p => addProductToPurchaseMemoryStore(p));
                    }
                    if (searchInput.value.trim().toLowerCase() === lowerQuery) {
                        renderPurchaseSearchResults(data);
                    }
                }
            } catch (err) {
                console.warn('[Purchase] Background search fetch error, keeping local store:', err);
            }
        }, 200);
    });

    searchInput.addEventListener('focus', () => {
        if (searchInput.value.trim().length === 0) showDefaultProductsPurchase();
    });

    document.addEventListener('click', (e) => {
        if (!searchInput.contains(e.target) && !searchResultsDiv.contains(e.target)) searchResultsDiv.style.display = 'none';
        if (suggestionsDiv && !batchInput.contains(e.target) && !suggestionsDiv.contains(e.target)) suggestionsDiv.classList.remove('show');
    });

    searchInput.addEventListener('keydown', (e) => {
        const srItems = searchResultsDiv.querySelectorAll('button.search-item');
        const dropOpen = searchResultsDiv.style.display !== 'none' && srItems.length > 0;

        if (e.key === 'ArrowDown') {
            if (!dropOpen) return;
            e.preventDefault();
            searchSelectedIndex = Math.min(searchSelectedIndex + 1, srItems.length - 1);
            updateSearchSelection();
        } else if (e.key === 'ArrowUp') {
            if (!dropOpen) return;
            e.preventDefault();
            searchSelectedIndex = Math.max(searchSelectedIndex - 1, 0);
            updateSearchSelection();
        } else if (e.key === 'Enter') {
            if (dropOpen) {
                e.preventDefault();
                const targetIdx = searchSelectedIndex >= 0 ? searchSelectedIndex : 0;
                srItems[targetIdx]?.click();
                searchSelectedIndex = -1;
            }
        } else if (e.key === 'Escape') {
            searchResultsDiv.style.display = 'none';
            searchSelectedIndex = -1;
        }
    });

    batchInput.addEventListener('input', (e) => {
        if (suggestionsDiv) suggestionsDiv.classList.remove('show');
        applyPreviousBatchMatchIfFound(e.target.value);
    });
    batchInput.addEventListener('paste', () => {
        setTimeout(() => applyPreviousBatchMatchIfFound(batchInput.value), 5);
    });
    batchInput.addEventListener('change', (e) => {
        applyPreviousBatchMatchIfFound(e.target.value);
    });

    // Sync expiry hidden
    function syncExpiryHidden() {
        const hint = document.getElementById('expiryHint');
        if (expiryFormat === 'dropdown') {
            const mSelect = document.getElementById('itemExpiryMonth');
            const ySelect = document.getElementById('itemExpiryYear');
            const month = mSelect ? mSelect.value : '';
            const year = ySelect ? ySelect.value : '';
            if (month && year) {
                document.getElementById('itemExpiry').value = `${year}-${month}`;
                mSelect.classList.remove('is-invalid');
                ySelect.classList.remove('is-invalid');
                return true;
            } else {
                document.getElementById('itemExpiry').value = '';
                return false;
            }
        } else {
            const input = document.getElementById('itemExpiryInput');
            if (!input) return false;
            const val = input.value.trim();
            if (!val) {
                document.getElementById('itemExpiry').value = '';
                hint.style.display = 'none';
                input.classList.remove('is-invalid');
                return false;
            }
            const parsed = ExpiryDateHelper.parse(val);
            if (parsed) {
                document.getElementById('itemExpiry').value = parsed.iso;
                input.classList.remove('is-invalid');
                const expDate = new Date(parsed.year, parsed.month - 1, 1);
                const today = new Date(); today.setDate(1); today.setHours(0, 0, 0, 0);
                if (expDate < today) {
                    hint.style.color = '#dc3545';
                    hint.textContent = '⚠ Expiry is in the past!';
                    hint.style.display = 'block';
                } else if ((expDate - today) / (1000 * 60 * 60 * 24 * 30) < 3) {
                    hint.style.color = '#fd7e14';
                    hint.textContent = '⚠ Expires within 3 months';
                    hint.style.display = 'block';
                } else {
                    hint.style.display = 'none';
                }
                return true;
            } else {
                document.getElementById('itemExpiry').value = '';
                if (val.length >= 2) {
                    hint.style.color = '#dc3545';
                    hint.textContent = 'Format: MM-YY (e.g. 04-26 or type 0426)';
                    hint.style.display = 'block';
                    input.classList.add('is-invalid');
                }
                return false;
            }
        }
    }
    window.syncExpiryHidden = syncExpiryHidden;

    if (expiryFormat === 'dropdown') {
        document.getElementById('itemExpiryMonth')?.addEventListener('change', syncExpiryHidden);
        document.getElementById('itemExpiryYear')?.addEventListener('change', syncExpiryHidden);
    } else {
        const expInput = document.getElementById('itemExpiryInput');
        if (expInput) ExpiryDateHelper.attachAutoFormatter(expInput, syncExpiryHidden);
    }

    // Global Enter key navigation
    document.getElementById('invoiceNumber')?.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
            e.preventDefault();
            const dtEl = document.getElementById('purchaseDate');
            if (dtEl) {
                dtEl.focus();
                dtEl.select();
            }
        }
    });
    document.getElementById('purchaseDate')?.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
            e.preventDefault();
            const dtEl = e.target;
            if (!finalizePurchaseDateInput(dtEl, true)) {
                dtEl.focus();
                dtEl.select();
                return;
            }
            savePurchaseDraft();
            document.getElementById('productSearch')?.focus();
        }
    });

    const formInputs = (expiryFormat === 'dropdown') ? [
        'productSearch', 'itemBatch', 'itemExpiryMonth', 'itemExpiryYear',
        'itemQty', 'itemFreeQty', 'itemPrice', 'itemTax', 'itemMrp'
    ] : [
        'productSearch', 'itemBatch', 'itemExpiryInput',
        'itemQty', 'itemFreeQty', 'itemPrice', 'itemTax', 'itemMrp'
    ];

    formInputs.forEach((id, idx) => {
        const el = document.getElementById(id);
        if (!el) return;
        el.addEventListener('keydown', (e) => {
            if (e.key !== 'Enter') return;
            if (id === 'productSearch') {
                if (searchResultsDiv.style.display !== 'none' && searchSelectedIndex > -1) return;
                e.preventDefault();
                if (!selectedProduct) { showToast('Select a medicine from the list', 'error'); return; }
                const batchEl = document.getElementById('itemBatch');
                batchEl.focus(); batchEl.select();
                return;
            }
            if (id === 'itemBatch') {
                e.preventDefault();
                const matched = applyPreviousBatchMatchIfFound(el.value);
                if (matched) {
                    const qtyEl = document.getElementById('itemQty');
                    if (qtyEl) { qtyEl.focus(); qtyEl.select(); return; }
                }
                if (expiryFormat === 'dropdown') document.getElementById('itemExpiryMonth')?.focus();
                else { const expEl = document.getElementById('itemExpiryInput'); if (expEl) { expEl.focus(); expEl.select(); } }
                return;
            }
            if (id === 'itemExpiryInput') {
                e.preventDefault();
                const inputEl = document.getElementById('itemExpiryInput');
                const expiryExempt = isExpiryExemptProduct(selectedProduct);

                if (expiryExempt && (!inputEl.value.trim() || !ExpiryDateHelper.parse(inputEl.value))) {
                    inputEl.classList.remove('is-invalid');
                    syncExpiryHidden();
                    const qtyEl = document.getElementById('itemQty');
                    if (qtyEl) { qtyEl.focus(); qtyEl.select(); }
                    return;
                }

                const parsed = ExpiryDateHelper.parse(inputEl.value);
                if (!parsed) {
                    showToast('Enter a valid expiry, e.g. 04-26 or type 0426', 'error');
                    inputEl.classList.add('is-invalid');
                    inputEl.focus();
                    return;
                }
                inputEl.value = parsed.display;
                syncExpiryHidden();
                const qtyEl = document.getElementById('itemQty');
                if (qtyEl) { qtyEl.focus(); qtyEl.select(); }
                return;
            }
            if (id === 'itemTax') {
                e.preventDefault();
                document.getElementById('itemMrp').focus();
                return;
            }
            if (id === 'itemMrp') {
                e.preventDefault();
                document.getElementById('addItemBtn').click();
                return;
            }
            e.preventDefault();
            let nextIdx = idx + 1;
            while (nextIdx < formInputs.length) {
                const nextEl = document.getElementById(formInputs[nextIdx]);
                if (nextEl && !nextEl.disabled && nextEl.readOnly !== true) {
                    nextEl.focus();
                    if (nextEl.select) nextEl.select();
                    break;
                }
                nextIdx++;
            }
        });
    });

    document.getElementById('addItemBtn')?.addEventListener('click', () => addItem());
    ['itemQty', 'itemFreeQty'].forEach(id => {
        document.getElementById(id)?.addEventListener('input', () => updateUnitPreview());
    });
    ['itemPrice', 'itemTax', 'itemDisc'].forEach(id => {
        document.getElementById(id)?.addEventListener('input', () => updateItemTotal());
        document.getElementById(id)?.addEventListener('change', () => updateItemTotal());
    });
    document.getElementById('summaryDiscount')?.addEventListener('input', () => calculateDiscount('amt'));
    document.getElementById('summaryDiscountPerc')?.addEventListener('input', () => calculateDiscount('perc'));
    const roundOffEl = document.getElementById('summaryRoundOff');
    if (roundOffEl) {
        roundOffEl.addEventListener('input', () => {
            if (roundOffEl.value.trim() === '') {
                window.__purchaseManualRoundOff = false;
                calculateSummary({ preserveRoundOffInput: true });
            } else {
                window.__purchaseManualRoundOff = true;
                calculateSummary({ preserveRoundOffInput: true });
            }
            savePurchaseDraft();
        });
        roundOffEl.addEventListener('change', () => {
            const raw = roundOffEl.value.trim();
            if (!raw) {
                window.__purchaseManualRoundOff = false;
                calculateSummary();
            } else {
                let val = parseFloat(raw);
                if (!Number.isFinite(val)) {
                    window.__purchaseManualRoundOff = false;
                    calculateSummary();
                } else {
                    val = Math.max(-5, Math.min(5, val));
                    roundOffEl.value = val.toFixed(2);
                    window.__purchaseManualRoundOff = true;
                    calculateSummary();
                }
            }
            savePurchaseDraft();
        });
    }

    if (window.EP_CONFIG?.editData) {
        populateEditData(window.EP_CONFIG.editData);
        restorePurchaseDraft();
    } else {
        restorePurchaseDraft();
    }

    ['supplierSelect', 'supplierSearchInput', 'invoiceNumber', 'purchaseDate', 'summaryDiscount', 'summaryDiscountPerc', 'summaryPaymentMode'].forEach(id => {
        const el = document.getElementById(id);
        if (el) {
            el.addEventListener('input', savePurchaseDraft);
            el.addEventListener('change', savePurchaseDraft);
        }
    });

    // Real-time live duplicate invoice check bindings
    const invInputEl = document.getElementById('invoiceNumber');
    if (invInputEl) {
        invInputEl.addEventListener('input', () => debouncedCheckDuplicateInvoice(true));
        invInputEl.addEventListener('change', () => checkDuplicateInvoice(true));
        invInputEl.addEventListener('blur', () => checkDuplicateInvoice(true));
    }
    const suppSelectEl = document.getElementById('supplierSelect');
    if (suppSelectEl) {
        suppSelectEl.addEventListener('change', () => debouncedCheckDuplicateInvoice(true));
    }

    window.addEventListener('load', () => showDefaultProductsPurchase());
});

function populateEditData(data) {
    if (!data) return;
    document.getElementById('supplierSelect').value = data.supplier_id || '';
    const _suppSel = document.getElementById('supplierSelect');
    const _suppSI = document.getElementById('supplierSearchInput');
    if (_suppSI && _suppSel.value) {
        const _selOpt = _suppSel.options[_suppSel.selectedIndex];
        if (_selOpt) _suppSI.value = _selOpt.text.split(' | ')[0];
    }
    document.getElementById('invoiceNumber').value = data.invoice_number || '';
    if (data.voucher_number) {
        const badge = document.getElementById('editVoucherBadge');
        if (badge) {
            badge.innerText = 'Voucher: ' + data.voucher_number;
            badge.classList.remove('d-none');
        }
    }
    document.getElementById('purchaseDate').value = formatPurchaseDateDisplay(data.purchase_date);
    document.getElementById('summaryDiscount').value = parseFloat(data.discount_amount || 0).toFixed(2);
    document.getElementById('summaryDiscountPerc').value = parseFloat(data.discount_percentage || 0).toFixed(2);
    if (data.payment_mode) document.getElementById('summaryPaymentMode').value = data.payment_mode;
    items = data.items || [];
    renderTable();
    calculateDiscount('amt');
    if (data.total_amount !== undefined && data.total_amount !== null && document.getElementById('summaryRoundOff')) {
        const currentGrand = parseFloat(document.getElementById('summaryGrandTotal')?.innerText.replace(/[^0-9.-]+/g, '')) || 0;
        const currentRound = parseFloat(document.getElementById('summaryRoundOff').value) || 0;
        const netBeforeRound = currentGrand - currentRound;
        const savedDelta = Math.round((parseFloat(data.total_amount) - netBeforeRound) * 100) / 100;
        if (Math.abs(savedDelta - currentRound) > 0.005 && Math.abs(savedDelta) <= 5) {
            document.getElementById('summaryRoundOff').value = savedDelta.toFixed(2);
            window.__purchaseManualRoundOff = true;
            calculateSummary();
        }
    }
}

window.addEventListener('beforeunload', function(e) {
    if (window.__isPurchaseSubmitting) return;
    savePurchaseDraft();
    const isEdit = Boolean(window.EP_CONFIG?.editData);
    const serverItems = window.EP_CONFIG?.editData?.items || [];
    const isDirty = isEdit
        ? (JSON.stringify(items) !== JSON.stringify(serverItems))
        : (items && items.length > 0);
    if (isDirty) {
        e.preventDefault();
        e.returnValue = 'You have unsaved purchase items. Are you sure you want to leave or refresh?';
        return e.returnValue;
    }
});
