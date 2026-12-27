// ==================== QUICK SELECT WIDGET ====================
(function() {
    function closeAllQuickSelectDropdowns() {
        document.querySelectorAll('.qs-dropdown').forEach(dropdown => {
            dropdown.style.display = 'none';
        });
    }

    window.closeAllQuickSelectDropdowns = closeAllQuickSelectDropdowns;

    function restoreOpenModalStack() {
        const openModals = Array.from(document.querySelectorAll('.modal.show'));
        if (openModals.length === 0) {
            document.querySelectorAll('.modal-backdrop').forEach(backdrop => backdrop.remove());
            document.body.classList.remove('modal-open');
            document.body.style.removeProperty('overflow');
            document.body.style.removeProperty('padding-right');
            return;
        }

        const backdrops = Array.from(document.querySelectorAll('.modal-backdrop'));
        backdrops.forEach((backdrop, index) => {
            if (index < backdrops.length - 1) backdrop.remove();
        });

        const remainingBackdrop = document.querySelector('.modal-backdrop');
        if (remainingBackdrop) {
            remainingBackdrop.style.zIndex = '1040';
        }

        openModals.forEach(modal => {
            if (modal.id === 'quickAddModal') {
                modal.style.zIndex = '1050';
            } else if (modal.id === 'editProductModal' || modal.id === 'editItemModal' || modal.id === 'masterAddModal') {
                modal.style.zIndex = '1070';
            }
        });

        document.body.classList.add('modal-open');
    }

    window.restoreOpenModalStack = restoreOpenModalStack;

    function attachStackedModalHandlers(modalEl) {
        if (!modalEl || modalEl.dataset.stackWired === '1') return;
        modalEl.dataset.stackWired = '1';

        modalEl.addEventListener('show.bs.modal', function() {
            const openBackdrops = document.querySelectorAll('.modal-backdrop').length;
            const baseZ = 1060 + (openBackdrops * 20);
            modalEl.style.zIndex = baseZ + 10;
            setTimeout(() => {
                const backdrops = document.querySelectorAll('.modal-backdrop');
                const thisBackdrop = backdrops[backdrops.length - 1];
                if (thisBackdrop) thisBackdrop.style.zIndex = baseZ;
            }, 0);
        });

        modalEl.addEventListener('hidden.bs.modal', function() {
            modalEl.style.zIndex = '';
            if (document.querySelectorAll('.modal.show').length > 0) {
                document.body.classList.add('modal-open');
            }
        });
    }

    window.attachStackedModalHandlers = attachStackedModalHandlers;

    function initQuickSelect(selectId) {
        const sel = document.getElementById(selectId);
        const input = document.getElementById('qs-input-' + selectId);
        const drop = document.getElementById('qs-drop-' + selectId);
        const clearBtn = document.getElementById('qs-clear-' + selectId);
        if (!sel || !input) return;
        let activeIndex = -1;
        let visibleOptions = [];

        function getOptions() {
            return Array.from(sel.options).filter(o => o.value).map(o => ({value: o.value, text: o.text.trim()}));
        }

        function renderDrop(opts) {
            visibleOptions = opts;
            activeIndex = -1;
            drop.innerHTML = '';
            opts.forEach((opt, index) => {
                const div = document.createElement('div');
                div.className = 'qs-item';
                div.textContent = opt.text;
                div.dataset.index = String(index);
                div.onclick = () => {
                    sel.value = opt.value;
                    input.value = opt.text;
                    drop.style.display = 'none';
                    if (clearBtn) clearBtn.style.display = 'inline-block';
                    activeIndex = -1;
                };
                drop.appendChild(div);
            });
            drop.style.display = 'block';
        }

        function updateActiveItem() {
            const items = Array.from(drop.querySelectorAll('.qs-item'));
            items.forEach((item, index) => {
                item.classList.toggle('qs-active', index === activeIndex);
            });
            if (activeIndex >= 0) {
                items[activeIndex]?.scrollIntoView({block: 'nearest'});
            }
        }

        function selectActiveItem() {
            if (activeIndex < 0 || !visibleOptions[activeIndex]) return false;
            const opt = visibleOptions[activeIndex];
            sel.value = opt.value;
            input.value = opt.text;
            drop.style.display = 'none';
            if (clearBtn) clearBtn.style.display = 'inline-block';
            activeIndex = -1;
            return true;
        }

        input.addEventListener('focus', () => renderDrop(getOptions()));
        input.addEventListener('input', () => {
            const q = input.value.toLowerCase();
            const filtered = getOptions().filter(o => o.text.toLowerCase().includes(q));
            renderDrop(filtered);
        });

        input.addEventListener('keydown', event => {
            if (event.key === 'ArrowDown') {
                event.preventDefault();
                if (drop.style.display === 'none') {
                    renderDrop(getOptions());
                }
                if (visibleOptions.length > 0) {
                    activeIndex = Math.min(activeIndex + 1, visibleOptions.length - 1);
                    updateActiveItem();
                }
            } else if (event.key === 'ArrowUp') {
                event.preventDefault();
                if (visibleOptions.length > 0) {
                    activeIndex = activeIndex <= 0 ? visibleOptions.length - 1 : activeIndex - 1;
                    updateActiveItem();
                }
            } else if (event.key === 'Enter') {
                if (drop.style.display !== 'none' && visibleOptions.length > 0) {
                    event.preventDefault();
                    if (activeIndex < 0) activeIndex = 0;
                    selectActiveItem();
                }
            } else if (event.key === 'Escape') {
                event.preventDefault();
                drop.style.display = 'none';
                activeIndex = -1;
            }
        });

        document.addEventListener('pointerdown', event => {
            const wrap = document.getElementById('qs-wrap-' + selectId);
            if (wrap && !wrap.contains(event.target)) {
                drop.style.display = 'none';
            }
        });

        window.qsClear = function(id) {
            document.getElementById(id).value = '';
            const inp = document.getElementById('qs-input-' + id);
            if (inp) inp.value = '';
            const btn = document.getElementById('qs-clear-' + id);
            if (btn) btn.style.display = 'none';
            const activeDrop = document.getElementById('qs-drop-' + id);
            if (activeDrop) activeDrop.style.display = 'none';
        };
    }

    document.addEventListener('DOMContentLoaded', () => {
        ['quickTax', 'quickSchedule', 'quickContent', 'quickCompany', 'quickType'].forEach(initQuickSelect);

        document.querySelectorAll('.qs-dropdown').forEach(dropdown => {
            dropdown.style.display = 'none';
        });

        const quickAddModal = document.getElementById('quickAddModal');
        if (quickAddModal) {
            quickAddModal.addEventListener('hidden.bs.modal', function() {
                window._openingOcrQuickAddMissingIndex = null;
            });
        }

        // Stacked Modal Fix for nested modals (Quick Add, Master Add, Edit Item) over OCR Modal
        ['quickAddModal', 'masterAddModal', 'editItemModal', 'editProductModal'].forEach(id => {
            attachStackedModalHandlers(document.getElementById(id));
        });
    });
})();

// Quick Add Product Handler
async function handleSaveQuickProduct() {
    const name = (document.getElementById('quickName') || {}).value?.trim();
    if (!name) {
        showToast('Medicine name is required', 'error');
        return;
    }

    const packing = (document.getElementById('quickPacking') || {}).value?.trim() || '';
    const conv = parseInt((document.getElementById('quickConv') || {}).value) || 1;
    const tax_id = (document.getElementById('quickTax') || {}).value || null;
    const schedule_id = (document.getElementById('quickSchedule') || {}).value || null;
    const content_id = (document.getElementById('quickContent') || {}).value || null;
    const company_id = (document.getElementById('quickCompany') || {}).value || null;
    const type_id = (document.getElementById('quickType') || {}).value || null;
    const hsn_code = (document.getElementById('quickHsn') || {}).value?.trim() || null;

    const getSelectedText = (id) => {
        const el = document.getElementById(id);
        return (el && el.value && el.selectedIndex >= 0) ? el.options[el.selectedIndex].text.trim() : '';
    };
    const productTypeName = getSelectedText('quickType');
    const scheduleName = getSelectedText('quickSchedule');
    const companyName = getSelectedText('quickCompany');
    const saltName = getSelectedText('quickContent');

    // Get Tax Rate
    const taxSelect = document.getElementById('quickTax');
    let taxRate = 0;
    if (taxSelect && taxSelect.selectedIndex >= 0) {
        const opt = taxSelect.options[taxSelect.selectedIndex];
        if (opt?.dataset?.rate) {
            taxRate = parseFloat(opt.dataset.rate) || 0;
        } else {
            const m = (opt?.text || '').match(/(\d+(\.\d+)?)/);
            if (m) taxRate = parseFloat(m[1]) || 0;
        }
    }

    const data = {
        name: name,
        packing: packing,
        conversion_factor: conv,
        tax_id: tax_id,
        schedule_id: schedule_id,
        content_id: content_id,
        company_id: company_id,
        type_id: type_id,
        hsn_code: hsn_code
    };

    const clearFormAndModal = () => {
        const modal = bootstrap.Modal.getInstance(document.getElementById('quickAddModal'));
        if (modal) modal.hide();

        document.getElementById('quickName').value = '';
        document.getElementById('quickPacking').value = '';
        document.getElementById('quickHsn').value = '';
        const convEl = document.getElementById('quickConv');
        if (convEl) convEl.value = 1;
        ['quickTax','quickSchedule','quickContent','quickCompany','quickType'].forEach(id => {
            const el = document.getElementById(id);
            if (el) el.value = '';
            typeof qsClear === 'function' && qsClear(id);
        });
    };

    const handleOffline = async () => {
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
            content_id: content_id,
            salt: saltName,
            company_id: company_id,
            company_name: companyName,
            type_id: type_id,
            hsn_code: hsn_code,
            is_offline: true,
            batches: []
        };

        const addedToOcrPreview = _openingOcrAddQuickAddedProduct(offlineProd);
        addProductToOpeningMemoryStore(offlineProd);

        if (typeof OfflineSync !== 'undefined') {
            await OfflineSync.cacheNewProduct(offlineProd);
            await OfflineSync.queueRequest(
                OfflineSync.masterStore,
                '/api/products/quick-add/',
                data,
                `Medicine "${name}" saved locally (Offline mode ✓)`
            );
        }

        clearFormAndModal();
        showToast(`Medicine "${name}" added locally (Offline ✓)`);

        if (!addedToOcrPreview) {
            const searchInput = document.getElementById('newProductSearch');
            if (searchInput) {
                searchInput.value = name;
                selectProductForOpening(offlineProd);
            }
        }
    };

    if (!navigator.onLine) {
        await handleOffline();
        return;
    }

    try {
        const res = await fetch("/api/products/quick-add/", {
            method: 'POST',
            silent: true,
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': csrfToken,
                'X-Requested-With': 'XMLHttpRequest'
            },
            body: JSON.stringify(data)
        });

        const result = await res.json().catch(() => ({}));

        if (res.ok && result.success) {
            showToast('Medicine added successfully!', 'success');

            const onlineProd = {
                id: result.id,
                name: result.name || name,
                product_name: result.name || name,
                packing: packing,
                product_packing: packing,
                conversion_factor: conv,
                product_type_name: result.product_type_name || productTypeName,
                tax_rate: taxRate,
                tax_id: tax_id,
                schedule_id: schedule_id,
                schedule_name: scheduleName,
                company_id: company_id,
                company_name: companyName,
                salt: saltName,
                hsn_code: hsn_code,
                batches: []
            };

            addProductToOpeningMemoryStore(onlineProd);
            if (typeof OfflineSync !== 'undefined') {
                OfflineSync.cacheNewProduct(onlineProd);
            }

            const addedToOcrPreview = _openingOcrAddQuickAddedProduct(onlineProd);
            clearFormAndModal();

            if (!addedToOcrPreview) {
                const searchInput = document.getElementById('newProductSearch');
                if (searchInput) {
                    searchInput.value = result.name || name;
                    selectProductForOpening(onlineProd);
                }
            }
        } else {
            showToast(result.error || 'Failed to save medicine', 'error');
        }
    } catch (e) {
        console.warn('Network failed for opening stock quick add, saving offline:', e);
        await handleOffline();
    }
}

// ==================== EXPIRY DATE HELPER (Same as Purchase Entry) ====================
const ExpiryDateHelper = {
    CURRENT_CENTURY: Math.floor(new Date().getFullYear() / 100) * 100,

    parse(raw) {
        if (!raw || typeof raw !== 'string') return null;
        const trimmed = raw.trim();
        if (/^\d{4}-\d{2}-\d{2}$/.test(trimmed)) {
            const [yStr, mStr] = trimmed.split('-');
            const y = parseInt(yStr, 10);
            const m = parseInt(mStr, 10);
            if (m >= 1 && m <= 12 && y >= 2000 && y <= 2100) {
                return {
                    month: m,
                    year: y,
                    iso: `${y}-${String(m).padStart(2, '0')}`,
                    display: `${String(m).padStart(2, '0')}-${String(y).slice(-2)}`
                };
            }
        }

        const cleaned = trimmed.replace(/[\/\.\s_]+/g, '-');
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
        if (!inputEl || inputEl.dataset.expiryFormatted === '1') return;
        inputEl.dataset.expiryFormatted = '1';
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

function getOpeningExpiryFormat() {
    if (window.EP_CONFIG?.expiryFormat) return window.EP_CONFIG.expiryFormat;
    if (document.getElementById('newExpiryMonth') && document.getElementById('newExpiryYear')) return 'dropdown';
    return 'text';
}

function populateExpiryYearSelect(selectEl, extraYear = null) {
    if (!selectEl) return;
    if (selectEl.options.length <= 1) {
        const currentYear = new Date().getFullYear();
        for (let y = currentYear - 2; y <= currentYear + 15; y++) {
            selectEl.add(new Option(String(y), String(y)));
        }
    }
    if (extraYear) {
        const yStr = String(extraYear);
        const exists = Array.from(selectEl.options).some(opt => opt.value === yStr);
        if (!exists) {
            selectEl.add(new Option(yStr, yStr));
        }
    }
}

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

function updateExpiryHintState(hintEl, parsed) {
    if (!hintEl) return;
    if (!parsed) {
        hintEl.style.display = 'none';
        return;
    }
    const expDate = new Date(parsed.year, parsed.month - 1, 1);
    const today = new Date();
    today.setDate(1);
    today.setHours(0, 0, 0, 0);
    if (expDate < today) {
        hintEl.style.color = '#dc3545';
        hintEl.textContent = '⚠ Expiry is in the past!';
        hintEl.style.display = 'block';
    } else if ((expDate - today) / (1000 * 60 * 60 * 24 * 30) < 3) {
        hintEl.style.color = '#fd7e14';
        hintEl.textContent = '⚠ Expires within 3 months';
        hintEl.style.display = 'block';
    } else {
        hintEl.style.display = 'none';
    }
}

function syncOpeningExpiryHidden() {
    const hiddenEl = document.getElementById('newExpiry');
    const hint = document.getElementById('expiryHint');
    if (!hiddenEl) return false;
    const expiryFormat = getOpeningExpiryFormat();

    if (expiryFormat === 'dropdown') {
        const mSelect = document.getElementById('newExpiryMonth');
        const ySelect = document.getElementById('newExpiryYear');
        const month = mSelect ? mSelect.value : '';
        const year = ySelect ? ySelect.value : '';
        if (month && year) {
            hiddenEl.value = `${year}-${month}`;
            mSelect.classList.remove('is-invalid');
            ySelect.classList.remove('is-invalid');
            updateExpiryHintState(hint, { month: parseInt(month, 10), year: parseInt(year, 10) });
            return true;
        }
        hiddenEl.value = '';
        if (hint) hint.style.display = 'none';
        return false;
    }

    const input = document.getElementById('newExpiryInput');
    if (!input) {
        const parsed = ExpiryDateHelper.parse(hiddenEl.value);
        return Boolean(parsed);
    }
    const val = input.value.trim();
    if (!val) {
        hiddenEl.value = '';
        if (hint) hint.style.display = 'none';
        input.classList.remove('is-invalid');
        return false;
    }
    const parsed = ExpiryDateHelper.parse(val);
    if (parsed) {
        hiddenEl.value = parsed.iso;
        input.classList.remove('is-invalid');
        updateExpiryHintState(hint, parsed);
        return true;
    }
    hiddenEl.value = '';
    if (val.length >= 2) {
        if (hint) {
            hint.style.color = '#dc3545';
            hint.textContent = 'Format: MM-YY (e.g. 04-26 or type 0426)';
            hint.style.display = 'block';
        }
        input.classList.add('is-invalid');
    } else if (hint) {
        hint.style.display = 'none';
    }
    return false;
}
window.syncOpeningExpiryHidden = syncOpeningExpiryHidden;

// ==================== MAIN VARIABLES ====================
let openingItems = [];
let selectedProductForAdd = null;
let currentSearchResults = [];
let searchSelectedIndex = -1;
let masterAddModal;
let _openingMasterMemoryStore = [];
let _openingSearchDebounceTimer = null;
let _openingSearchAbortController = null;
let _lastProductSelectWarnAt = 0;
let _openingDraftSaveTimer = null;
window.__openingStockDirty = false;

function escapeHtml(str) {
    return String(str ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

// Toast
let _epToastTimer = null;
function showToast(msg, type = 'success') {
    const toast = document.getElementById('epToast');
    if (!toast) return;
    if (_epToastTimer) clearTimeout(_epToastTimer);
    toast.innerHTML = `<i class="fas fa-${type === 'error' ? 'exclamation' : 'check'}-circle"></i> ${msg}`;
    toast.className = 'ep-toast ' + (type === 'error' ? 'error' : '');
    toast.classList.add('show');
    _epToastTimer = setTimeout(() => toast.classList.remove('show'), 2800);
}

// Product selection validation helpers
function hasValidSelectedProduct() {
    if (!selectedProductForAdd || !selectedProductForAdd.id) return false;
    const searchEl = document.getElementById('newProductSearch');
    const typed = (searchEl?.value || '').trim().toLowerCase();
    const expected = (selectedProductForAdd.name || selectedProductForAdd.product_name || '').trim().toLowerCase();
    return Boolean(typed && expected && typed === expected);
}

function getNextEntryFieldIds() {
    const expiryIds = getOpeningExpiryFormat() === 'dropdown'
        ? ['newExpiryMonth', 'newExpiryYear']
        : ['newExpiryInput'];
    return ['newBatch', ...expiryIds, 'newQty', 'newMrp', 'newPrice', 'newTax'];
}

function syncEntryFieldsLockState() {
    const unlocked = hasValidSelectedProduct();
    getNextEntryFieldIds().forEach(id => {
        const el = document.getElementById(id);
        if (!el) return;
        el.classList.toggle('ep-entry-locked', !unlocked);
        if (!unlocked) {
            el.setAttribute('aria-disabled', 'true');
        } else {
            el.removeAttribute('aria-disabled');
        }
    });
    const addBtn = document.querySelector('.btn-add-item');
    if (addBtn) {
        addBtn.classList.toggle('ep-entry-locked', !unlocked);
    }
}

function requireProductSelection(message = 'Please select a product from the search bar first') {
    const now = Date.now();
    if (now - _lastProductSelectWarnAt > 1200) {
        _lastProductSelectWarnAt = now;
        showToast(message, 'error');
    }
    const searchEl = document.getElementById('newProductSearch');
    if (searchEl) {
        searchEl.classList.add('is-invalid');
        searchEl.focus();
        setTimeout(() => {
            if (document.activeElement !== searchEl) {
                searchEl.focus();
            }
        }, 0);
    }
}

// Update Total
function updateNewItemTotal() {
    const qty = parseFloat(document.getElementById('newQty')?.value) || 0;
    const price = parseFloat(document.getElementById('newPrice')?.value) || 0;
    const tax = parseFloat(document.getElementById('newTax')?.value) || 0;

    const subtotal = qty * price;
    const taxAmt = subtotal * (tax / 100);
    const total = subtotal + taxAmt;

    const el = document.getElementById('newTotalDisplay');
    if (el) el.textContent = '₹' + total.toFixed(2);
}

function focusOpeningExpiryField() {
    if (getOpeningExpiryFormat() === 'dropdown') {
        document.getElementById('newExpiryMonth')?.focus();
    } else {
        const expEl = document.getElementById('newExpiryInput');
        if (expEl) {
            expEl.focus();
            expEl.select();
        }
    }
}

// Add Item
function addOpeningItem() {
    if (!hasValidSelectedProduct()) {
        requireProductSelection();
        return;
    }

    syncOpeningExpiryHidden();
    let expiry = document.getElementById('newExpiry')?.value.trim() || '';
    const expiryExempt = isExpiryExemptProduct(selectedProductForAdd);
    if (!expiry) {
        if (expiryExempt) {
            expiry = '2099-12';
        } else {
            showToast('Expiry required', 'error');
            const expInput = document.getElementById('newExpiryInput');
            if (expInput) expInput.classList.add('is-invalid');
            focusOpeningExpiryField();
            return;
        }
    }

    const productName = selectedProductForAdd.name || selectedProductForAdd.product_name || document.getElementById('newProductSearch').value.trim();
    const item = {
        product_id: selectedProductForAdd.id,
        product_name: productName,
        product_type_name: selectedProductForAdd.product_type_name || selectedProductForAdd.type_name || '',
        schedule_name: selectedProductForAdd.schedule_name || '',
        batch_number: document.getElementById('newBatch').value.trim().toUpperCase() || 'OPENING',
        expiry_date: expiry,
        quantity: parseFloat(document.getElementById('newQty').value) || 0,
        purchase_price: parseFloat(document.getElementById('newPrice').value) || 0,
        mrp: parseFloat(document.getElementById('newMrp').value) || 0,
        tax_percentage: parseFloat(document.getElementById('newTax').value) || 0,
    };

    if (item.quantity <= 0) {
        showToast('Quantity must be greater than 0', 'error');
        const qtyEl = document.getElementById('newQty');
        qtyEl?.focus();
        qtyEl?.select();
        return;
    }

    const subtotal = item.quantity * item.purchase_price;
    item.tax_amount = subtotal * (item.tax_percentage / 100);
    item.total = subtotal + item.tax_amount;

    openingItems.push(item);
    window.__openingStockDirty = true;
    appendOpeningTableRow(item, openingItems.length - 1);
    updateSummary();
    clearAddRow();
    showToast('Item added successfully');
}

// ==================== EDIT ITEM MODAL ====================
let _editItemModalInstance = null;

function syncEditModalExpiryHint() {
    const hint = document.getElementById('editModalExpiryHint');
    const format = getOpeningExpiryFormat();
    if (format === 'dropdown') {
        const m = document.getElementById('editModalExpiryMonth')?.value;
        const y = document.getElementById('editModalExpiryYear')?.value;
        if (m && y) {
            document.getElementById('editModalExpiryMonth')?.classList.remove('is-invalid');
            document.getElementById('editModalExpiryYear')?.classList.remove('is-invalid');
            updateExpiryHintState(hint, { month: parseInt(m, 10), year: parseInt(y, 10) });
        } else if (hint) {
            hint.style.display = 'none';
        }
        return;
    }
    const input = document.getElementById('editModalExpiry');
    if (!input) return;
    const val = input.value.trim();
    if (!val) {
        input.classList.remove('is-invalid');
        if (hint) hint.style.display = 'none';
        return;
    }
    const parsed = ExpiryDateHelper.parse(val);
    if (parsed) {
        input.classList.remove('is-invalid');
        updateExpiryHintState(hint, parsed);
    } else if (val.length >= 2) {
        input.classList.add('is-invalid');
        if (hint) {
            hint.style.color = '#dc3545';
            hint.textContent = 'Format: MM-YY (e.g. 04-26)';
            hint.style.display = 'block';
        }
    } else if (hint) {
        hint.style.display = 'none';
    }
}

// Builds the edit popup once, directly under <body>, with matching purchase-entry expiry behavior.
function ensureEditItemModal() {
    const existing = document.querySelector('body > #editItemModal[data-built="js"]');
    if (existing) return existing;
    document.querySelectorAll('#editItemModal').forEach(el => el.remove());

    const format = getOpeningExpiryFormat();
    const expiryFieldHtml = format === 'dropdown' ? `
        <div class="col-6">
            <label class="form-label small fw-bold mb-1">Expiry <span id="editModalExpiryReq" class="text-danger">*</span></label>
            <div class="d-flex gap-1">
                <select id="editModalExpiryMonth" class="form-select">
                    <option value="">Month</option>
                    <option value="01">01 - Jan</option>
                    <option value="02">02 - Feb</option>
                    <option value="03">03 - Mar</option>
                    <option value="04">04 - Apr</option>
                    <option value="05">05 - May</option>
                    <option value="06">06 - Jun</option>
                    <option value="07">07 - Jul</option>
                    <option value="08">08 - Aug</option>
                    <option value="09">09 - Sep</option>
                    <option value="10">10 - Oct</option>
                    <option value="11">11 - Nov</option>
                    <option value="12">12 - Dec</option>
                </select>
                <select id="editModalExpiryYear" class="form-select">
                    <option value="">Year</option>
                </select>
            </div>
            <div id="editModalExpiryHint" class="expiry-hint-text" style="display:none;"></div>
        </div>` : `
        <div class="col-6">
            <label for="editModalExpiry" class="form-label small fw-bold mb-1">Expiry <span id="editModalExpiryReq" class="text-danger">*</span></label>
            <input type="text" id="editModalExpiry" class="form-control" placeholder="MM-YY (01-27)" maxlength="10" autocomplete="off" inputmode="numeric">
            <div id="editModalExpiryHint" class="expiry-hint-text" style="display:none;"></div>
        </div>`;

    const field = (id, label, type = 'text', col = 'col-6') => `
        <div class="${col}">
            <label for="${id}" class="form-label small fw-bold mb-1">${label}</label>
            <input type="${type}" id="${id}" class="form-control" ${type === 'number' ? 'min="0" step="any"' : ''}>
        </div>`;

    document.body.insertAdjacentHTML('beforeend', `
        <div class="modal fade" id="editItemModal" data-built="js" tabindex="-1" aria-hidden="true">
            <div class="modal-dialog modal-dialog-centered">
                <form class="modal-content" onsubmit="event.preventDefault(); saveEditedItem();">
                    <div class="modal-header">
                        <h5 class="modal-title"><i class="fas fa-edit me-2 text-primary"></i>Edit Item</h5>
                        <button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button>
                    </div>
                    <div class="modal-body">
                        <input type="hidden" id="editModalIndex">
                        <div class="row g-3">
                            ${field('editModalProductName', 'Medicine', 'text', 'col-12')}
                            ${field('editModalBatch', 'Batch No.')}
                            ${expiryFieldHtml}
                            ${field('editModalQty', 'Qty', 'number')}
                            ${field('editModalMrp', 'MRP', 'number')}
                            ${field('editModalPrice', 'Pur Rate', 'number')}
                            ${field('editModalTax', 'GST %', 'number')}
                        </div>
                        <div class="d-flex justify-content-between mt-3 pt-2 border-top fw-bold">
                            <span>Total</span><span id="editModalTotalDisplay" class="text-success">₹0.00</span>
                        </div>
                    </div>
                    <div class="modal-footer">
                        <button type="button" class="btn btn-secondary" data-bs-dismiss="modal">Cancel</button>
                        <button type="submit" class="btn btn-primary"><i class="fas fa-save me-1"></i> Update Item</button>
                    </div>
                </form>
            </div>
        </div>`);

    const builtModal = document.body.querySelector('#editItemModal[data-built="js"]');
    if (typeof attachStackedModalHandlers === 'function') {
        attachStackedModalHandlers(builtModal);
    }

    document.getElementById('editModalProductName').readOnly = true;
    ['editModalQty', 'editModalPrice', 'editModalTax'].forEach(id => {
        document.getElementById(id)?.addEventListener('input', updateEditModalTotal);
    });

    if (format === 'dropdown') {
        populateExpiryYearSelect(document.getElementById('editModalExpiryYear'));
        document.getElementById('editModalExpiryMonth')?.addEventListener('change', syncEditModalExpiryHint);
        document.getElementById('editModalExpiryYear')?.addEventListener('change', syncEditModalExpiryHint);
    } else {
        const expEl = document.getElementById('editModalExpiry');
        if (expEl) ExpiryDateHelper.attachAutoFormatter(expEl, syncEditModalExpiryHint);
    }

    const modalOrder = format === 'dropdown'
        ? ['editModalBatch', 'editModalExpiryMonth', 'editModalExpiryYear', 'editModalQty', 'editModalMrp', 'editModalPrice', 'editModalTax']
        : ['editModalBatch', 'editModalExpiry', 'editModalQty', 'editModalMrp', 'editModalPrice', 'editModalTax'];

    modalOrder.forEach((id, idx) => {
        const el = document.getElementById(id);
        if (!el) return;
        el.addEventListener('keydown', (e) => {
            if (e.key !== 'Enter') return;
            e.preventDefault();
            if (idx < modalOrder.length - 1) {
                const next = document.getElementById(modalOrder[idx + 1]);
                if (next) {
                    next.focus();
                    if (next.select) next.select();
                }
            } else {
                saveEditedItem();
            }
        });
    });

    builtModal.addEventListener('shown.bs.modal', () => {
        const batchEl = document.getElementById('editModalBatch');
        if (batchEl) {
            batchEl.focus();
            batchEl.select();
        }
    });

    _editItemModalInstance = bootstrap.Modal.getOrCreateInstance(builtModal);
    return builtModal;
}

// Opens a modal pre-filled with the item's data so it can be edited
window.editOpeningItem = function(idx) {
    const item = openingItems[idx];
    if (!item) return;

    const modalEl = ensureEditItemModal();
    document.getElementById('editModalIndex').value = idx;
    document.getElementById('editModalProductName').value = item.product_name || item.name || '';
    document.getElementById('editModalBatch').value = item.batch_number || '';
    document.getElementById('editModalQty').value = item.quantity;
    document.getElementById('editModalMrp').value = item.mrp;
    document.getElementById('editModalPrice').value = item.purchase_price;
    document.getElementById('editModalTax').value = item.tax_percentage;

    const exempt = isExpiryExemptProduct(item);
    const reqMark = document.getElementById('editModalExpiryReq');
    if (reqMark) reqMark.classList.toggle('d-none', exempt);

    const parsedExp = ExpiryDateHelper.parse(String(item.expiry_date || ''));
    const isSentinel = parsedExp && parsedExp.year === 2099 && parsedExp.month === 12;

    if (getOpeningExpiryFormat() === 'dropdown') {
        const mSel = document.getElementById('editModalExpiryMonth');
        const ySel = document.getElementById('editModalExpiryYear');
        if (parsedExp && !isSentinel) {
            populateExpiryYearSelect(ySel, parsedExp.year);
            if (mSel) mSel.value = String(parsedExp.month).padStart(2, '0');
            if (ySel) ySel.value = String(parsedExp.year);
        } else {
            populateExpiryYearSelect(ySel);
            if (mSel) mSel.value = '';
            if (ySel) ySel.value = '';
        }
        mSel?.classList.remove('is-invalid');
        ySel?.classList.remove('is-invalid');
    } else {
        const expEl = document.getElementById('editModalExpiry');
        if (expEl) {
            expEl.value = (parsedExp && !isSentinel) ? parsedExp.display : '';
            expEl.classList.remove('is-invalid');
        }
    }

    syncEditModalExpiryHint();
    updateEditModalTotal();

    if (!_editItemModalInstance) {
        _editItemModalInstance = bootstrap.Modal.getOrCreateInstance(modalEl);
    }
    _editItemModalInstance.show();
};

// Recalculate the live total shown inside the edit modal
function updateEditModalTotal() {
    const qty = parseFloat(document.getElementById('editModalQty')?.value) || 0;
    const price = parseFloat(document.getElementById('editModalPrice')?.value) || 0;
    const tax = parseFloat(document.getElementById('editModalTax')?.value) || 0;

    const subtotal = qty * price;
    const taxAmt = subtotal * (tax / 100);
    const total = subtotal + taxAmt;

    const el = document.getElementById('editModalTotalDisplay');
    if (el) el.textContent = '₹' + total.toFixed(2);
}

// Save the edited values back into openingItems[idx] with O(1) DOM update
window.saveEditedItem = function() {
    const idx = parseInt(document.getElementById('editModalIndex').value, 10);
    if (isNaN(idx) || !openingItems[idx]) return;

    const item = openingItems[idx];
    const exempt = isExpiryExemptProduct(item);
    let expiryIso = '';

    if (getOpeningExpiryFormat() === 'dropdown') {
        const mSel = document.getElementById('editModalExpiryMonth');
        const ySel = document.getElementById('editModalExpiryYear');
        const em = mSel?.value || '';
        const ey = ySel?.value || '';
        if (!em || !ey) {
            if (exempt) {
                expiryIso = '2099-12';
            } else {
                showToast('Valid expiry required', 'error');
                if (!em) mSel?.classList.add('is-invalid');
                if (!ey) ySel?.classList.add('is-invalid');
                (em ? ySel : mSel)?.focus();
                return;
            }
        } else {
            expiryIso = `${ey}-${em}`;
        }
    } else {
        const expEl = document.getElementById('editModalExpiry');
        const rawExp = expEl?.value.trim() || '';
        if (!rawExp) {
            if (exempt) {
                expiryIso = '2099-12';
            } else {
                showToast('Valid expiry required', 'error');
                expEl?.classList.add('is-invalid');
                expEl?.focus();
                return;
            }
        } else {
            const parsed = ExpiryDateHelper.parse(rawExp);
            if (!parsed) {
                showToast('Enter a valid expiry, e.g. 04-26 or type 0426', 'error');
                expEl?.classList.add('is-invalid');
                expEl?.focus();
                return;
            }
            expiryIso = parsed.iso;
        }
    }

    const qty = parseFloat(document.getElementById('editModalQty').value) || 0;
    if (qty <= 0) {
        showToast('Quantity must be greater than 0', 'error');
        document.getElementById('editModalQty')?.focus();
        return;
    }

    item.batch_number = document.getElementById('editModalBatch').value.trim().toUpperCase() || 'OPENING';
    item.expiry_date = expiryIso;
    item.quantity = qty;
    item.mrp = parseFloat(document.getElementById('editModalMrp').value) || 0;
    item.purchase_price = parseFloat(document.getElementById('editModalPrice').value) || 0;
    item.tax_percentage = parseFloat(document.getElementById('editModalTax').value) || 0;

    const subtotal = item.quantity * item.purchase_price;
    item.tax_amount = subtotal * (item.tax_percentage / 100);
    item.total = subtotal + item.tax_amount;
    window.__openingStockDirty = true;

    updateOpeningTableRow(idx);
    updateSummary();

    const modalEl = document.getElementById('editItemModal');
    const modalInstance = _editItemModalInstance || bootstrap.Modal.getInstance(modalEl);
    if (modalInstance) modalInstance.hide();

    showToast('Item updated successfully');
};

function clearAddRow() {
    const searchEl = document.getElementById('newProductSearch');
    if (searchEl) {
        searchEl.value = '';
        searchEl.classList.remove('is-invalid');
    }
    const batchEl = document.getElementById('newBatch');
    if (batchEl) batchEl.value = '';
    const hiddenExp = document.getElementById('newExpiry');
    if (hiddenExp) hiddenExp.value = '';
    if (getOpeningExpiryFormat() === 'dropdown') {
        const mSel = document.getElementById('newExpiryMonth');
        const ySel = document.getElementById('newExpiryYear');
        if (mSel) { mSel.value = ''; mSel.classList.remove('is-invalid'); }
        if (ySel) { ySel.value = ''; ySel.classList.remove('is-invalid'); }
    } else {
        const expInput = document.getElementById('newExpiryInput');
        if (expInput) {
            expInput.value = '';
            expInput.classList.remove('is-invalid');
        }
    }
    const expHint = document.getElementById('expiryHint');
    if (expHint) expHint.style.display = 'none';

    document.getElementById('newQty').value = '1';
    document.getElementById('newPrice').value = '';
    document.getElementById('newMrp').value = '';
    document.getElementById('newTax').value = '5';
    selectedProductForAdd = null;
    updateExpiryRequirement(null);
    syncEntryFieldsLockState();

    const productInfo = document.getElementById('productInfo');
    if (productInfo) {
        productInfo.innerHTML = '';
        productInfo.style.display = 'none';
    }
    updateNewItemTotal();
    if (searchEl) {
        searchEl.focus();
    }
}

function buildOpeningRowHtml(item, idx) {
    const expStr = String(item.expiry_date || '');
    const expDisplay = expStr ? (expStr.length >= 7 ? expStr.substring(0, 7) : expStr) : '-';
    return `<tr data-idx="${idx}">
        <td>${escapeHtml(item.product_name || item.name || '')}</td>
        <td>${escapeHtml(item.batch_number)}</td>
        <td>${escapeHtml(expDisplay)}</td>
        <td>${item.quantity}</td>
        <td>₹${(parseFloat(item.mrp) || 0).toFixed(2)}</td>
        <td>₹${(parseFloat(item.purchase_price) || 0).toFixed(2)}</td>
        <td>${parseFloat(item.tax_percentage) || 0}%</td>
        <td class="fw-bold text-end">₹${(parseFloat(item.total) || 0).toFixed(2)}</td>
        <td class="text-nowrap">
            <button type="button" data-action="edit" class="btn btn-sm btn-primary me-1" title="Edit item"><i class="fas fa-edit"></i></button>
            <button type="button" data-action="delete" class="btn btn-sm btn-danger" title="Delete item"><i class="fas fa-trash"></i></button>
        </td>
    </tr>`;
}

function updateOpeningTableRow(idx) {
    const tbody = document.getElementById('openingItemsBody');
    const item = openingItems[idx];
    if (!tbody || !item) return;
    const row = tbody.querySelector(`tr[data-idx="${idx}"]`);
    if (row) {
        row.outerHTML = buildOpeningRowHtml(item, idx);
    } else {
        renderOpeningTable();
    }
}

function appendOpeningTableRow(item, idx) {
    const tbody = document.getElementById('openingItemsBody');
    if (!tbody) return;
    if (openingItems.length <= 1 || tbody.querySelector('tr:not([data-idx])')) {
        renderOpeningTable();
        return;
    }
    tbody.insertAdjacentHTML('beforeend', buildOpeningRowHtml(item, idx));
}

function renderOpeningTable() {
    const tbody = document.getElementById('openingItemsBody');
    if (!tbody) return;

    if (openingItems.length === 0) {
        tbody.innerHTML = `<tr><td colspan="9" class="text-center py-4 text-muted">No items added yet.</td></tr>`;
        return;
    }

    const rows = new Array(openingItems.length);
    for (let i = 0; i < openingItems.length; i++) {
        rows[i] = buildOpeningRowHtml(openingItems[i], i);
    }
    tbody.innerHTML = rows.join('');
}

window.removeOpeningItem = function(idx) {
    openingItems.splice(idx, 1);
    window.__openingStockDirty = true;

    const tbody = document.getElementById('openingItemsBody');
    if (tbody && openingItems.length > 0) {
        const row = tbody.querySelector(`tr[data-idx="${idx}"]`);
        if (row) {
            let nextRow = row.nextElementSibling;
            row.remove();
            let curIdx = idx;
            while (nextRow) {
                nextRow.dataset.idx = String(curIdx);
                curIdx++;
                nextRow = nextRow.nextElementSibling;
            }
            updateSummary();
            return;
        }
    }

    renderOpeningTable();
    updateSummary();
};

function updateSummary() {
    let subTotal = 0, taxTotal = 0;
    for (let i = 0; i < openingItems.length; i++) {
        const item = openingItems[i];
        const lineAmount = (parseFloat(item.quantity) || 0) * (parseFloat(item.purchase_price) || 0);
        item.tax_amount = lineAmount * ((parseFloat(item.tax_percentage) || 0) / 100);
        subTotal += lineAmount;
        taxTotal += item.tax_amount;
    }
    const grand = subTotal + taxTotal;

    const subEl = document.getElementById('summarySubTotal');
    const taxEl = document.getElementById('summaryTax');
    const grandEl = document.getElementById('summaryGrandTotal');
    if (subEl) subEl.textContent = '₹' + subTotal.toFixed(2);
    if (taxEl) taxEl.textContent = '₹' + taxTotal.toFixed(2);
    if (grandEl) grandEl.textContent = '₹' + grand.toFixed(2);

    if (!isOpeningStockEditMode()) {
        clearTimeout(_openingDraftSaveTimer);
        _openingDraftSaveTimer = setTimeout(saveOpeningStockDraft, 300);
    }
}

// ── Opening Stock Draft Auto-Save & Recovery ──
function isOpeningStockEditMode() {
    return Boolean(
        window.openingStockId ||
        document.getElementById('editVoucherNumber') ||
        document.getElementById('editVoucherBadge')
    );
}

function getOpeningStockDraftKey() {
    const tenantId =
        window.CURRENT_TENANT_ID ||
        document.querySelector('meta[name="tenant-id"]')?.getAttribute('content') ||
        '';
    return tenantId
        ? `easypharma_opening_stock_draft_v1_${tenantId}`
        : 'easypharma_opening_stock_draft_v1';
}

function scheduleOpeningDraftSave() {
    if (isOpeningStockEditMode()) return;
    clearTimeout(_openingDraftSaveTimer);
    _openingDraftSaveTimer = setTimeout(saveOpeningStockDraft, 250);
}

function saveOpeningStockDraft() {
    clearTimeout(_openingDraftSaveTimer);
    _openingDraftSaveTimer = null;
    if (isOpeningStockEditMode()) return;
    try {
        syncOpeningExpiryHidden();
        const expHiddenVal = document.getElementById('newExpiry')?.value?.trim() || '';
        const expInputVal = document.getElementById('newExpiryInput')?.value?.trim() || '';

        const hasDraftRow = [
            'newProductSearch',
            'newBatch',
            'newExpiry',
            'newExpiryInput',
            'newExpiryMonth',
            'newExpiryYear',
            'newMrp',
            'newPrice'
        ].some(id => document.getElementById(id)?.value?.toString().trim());

        if ((openingItems && openingItems.length > 0) || hasDraftRow) {
            const draft = {
                opening_date: document.getElementById('opening_date')?.value || '',
                items: openingItems,
                add_row: {
                    product_name: document.getElementById('newProductSearch')?.value || '',
                    selected_product: hasValidSelectedProduct() ? {
                        id: selectedProductForAdd.id,
                        name: selectedProductForAdd.name || selectedProductForAdd.product_name || '',
                        product_name: selectedProductForAdd.product_name || selectedProductForAdd.name || '',
                        packing: selectedProductForAdd.packing || '',
                        conversion_factor: selectedProductForAdd.conversion_factor || 1,
                        tax_rate: selectedProductForAdd.tax_rate ?? selectedProductForAdd.tax ?? 5,
                        product_type_name: selectedProductForAdd.product_type_name || selectedProductForAdd.type_name || '',
                        schedule_id: selectedProductForAdd.schedule_id || null,
                        schedule_name: selectedProductForAdd.schedule_name || '',
                        company_id: selectedProductForAdd.company_id || null,
                        company_name: selectedProductForAdd.company_name || '',
                        hsn_code: selectedProductForAdd.hsn_code || ''
                    } : null,
                    batch_number: document.getElementById('newBatch')?.value || '',
                    expiry_date: expHiddenVal || expInputVal,
                    expiry_display: expInputVal,
                    quantity: document.getElementById('newQty')?.value || '1',
                    mrp: document.getElementById('newMrp')?.value || '',
                    purchase_price: document.getElementById('newPrice')?.value || '',
                    tax_percentage: document.getElementById('newTax')?.value || '5'
                },
                timestamp: Date.now()
            };
            localStorage.setItem(getOpeningStockDraftKey(), JSON.stringify(draft));
        } else {
            localStorage.removeItem(getOpeningStockDraftKey());
        }
    } catch (e) {
        console.warn('Failed to save opening stock draft', e);
    }
}

function clearOpeningStockDraft() {
    clearTimeout(_openingDraftSaveTimer);
    _openingDraftSaveTimer = null;
    try {
        localStorage.removeItem(getOpeningStockDraftKey());
    } catch (e) {}
}

function restoreOpeningStockDraft() {
    if (isOpeningStockEditMode()) return;
    try {
        const raw = localStorage.getItem(getOpeningStockDraftKey());
        if (!raw) return;
        const draft = JSON.parse(raw);
        if (draft && Array.isArray(draft.items)) {
            if (draft.items.length > 0) {
                openingItems = draft.items;
                window.__openingStockDirty = true;
            }
            if (draft.opening_date && document.getElementById('opening_date')) {
                document.getElementById('opening_date').value = draft.opening_date;
            }
            if (draft.add_row) {
                const row = draft.add_row;
                if (document.getElementById('newProductSearch')) document.getElementById('newProductSearch').value = row.product_name || '';
                if (document.getElementById('newBatch')) document.getElementById('newBatch').value = row.batch_number || '';
                if (document.getElementById('newQty')) document.getElementById('newQty').value = row.quantity || '1';
                if (document.getElementById('newMrp')) document.getElementById('newMrp').value = row.mrp || '';
                if (document.getElementById('newPrice')) document.getElementById('newPrice').value = row.purchase_price || '';
                if (document.getElementById('newTax')) document.getElementById('newTax').value = row.tax_percentage ?? '5';

                if (row.selected_product && row.selected_product.id) {
                    selectedProductForAdd = row.selected_product;
                    renderSelectedProductInfo(selectedProductForAdd);
                    updateExpiryRequirement(selectedProductForAdd);
                } else {
                    selectedProductForAdd = null;
                    updateExpiryRequirement(null);
                }

                const parsedExp = ExpiryDateHelper.parse(String(row.expiry_date || row.expiry_display || ''));
                const hiddenExpEl = document.getElementById('newExpiry');
                if (hiddenExpEl) hiddenExpEl.value = parsedExp ? parsedExp.iso : (row.expiry_date || '');

                if (getOpeningExpiryFormat() === 'dropdown') {
                    const mSel = document.getElementById('newExpiryMonth');
                    const ySel = document.getElementById('newExpiryYear');
                    if (ySel) populateExpiryYearSelect(ySel, parsedExp?.year || null);
                    if (mSel) mSel.value = parsedExp ? String(parsedExp.month).padStart(2, '0') : '';
                    if (ySel) ySel.value = parsedExp ? String(parsedExp.year) : '';
                } else {
                    const expInput = document.getElementById('newExpiryInput');
                    if (expInput) expInput.value = parsedExp ? parsedExp.display : (row.expiry_display || row.expiry_date || '');
                }
                syncOpeningExpiryHidden();
                syncEntryFieldsLockState();
                updateNewItemTotal();
            }
            renderOpeningTable();
            updateSummary();
            if (draft.items.length > 0 || draft.add_row) {
                showToast('⚡ Restored unsaved opening stock draft! <button type="button" class="btn btn-sm btn-outline-light ms-2" onclick="clearOpeningStockDraftAndReset()" style="padding:1px 6px;font-size:11px;">Clear Draft</button>', 'success');
            }
        }
    } catch (e) {
        console.warn('Failed to restore opening stock draft', e);
    }
}

window.clearOpeningStockDraftAndReset = function() {
    clearOpeningStockDraft();
    openingItems = [];
    window.__openingStockDirty = false;
    if (typeof clearAddRow === 'function') clearAddRow();
    selectedProductForAdd = null;
    syncEntryFieldsLockState();
    renderOpeningTable();
    updateSummary();
    showToast('Draft cleared', 'warning');
};

// Auto-save on date change & initial restore
document.addEventListener('DOMContentLoaded', function() {
    const dateEl = document.getElementById('opening_date');
    if (dateEl) {
        dateEl.addEventListener('change', () => {
            window.__openingStockDirty = true;
            saveOpeningStockDraft();
        });
    }
    ['newProductSearch', 'newBatch', 'newExpiryInput', 'newExpiry', 'newQty', 'newMrp', 'newPrice', 'newTax'].forEach(id => {
        const el = document.getElementById(id);
        if (!el) return;
        el.addEventListener('input', scheduleOpeningDraftSave);
    });
    ['newExpiryMonth', 'newExpiryYear'].forEach(id => {
        const el = document.getElementById(id);
        if (!el) return;
        el.addEventListener('change', scheduleOpeningDraftSave);
    });
    // Delay slightly to let editData load if in edit mode
    setTimeout(() => {
        if (!isOpeningStockEditMode() && openingItems.length === 0) {
            restoreOpeningStockDraft();
        }
        syncEntryFieldsLockState();
    }, 100);
});

// Guard before unload (only warn if items are actually modified/unsaved)
window.addEventListener('beforeunload', function(e) {
    if (window.__isOpeningStockSubmitting) return;
    const isEdit = isOpeningStockEditMode();
    const isDirty = isEdit
        ? Boolean(window.__openingStockDirty)
        : Boolean(window.__openingStockDirty || (openingItems && openingItems.length > 0));
    if (isDirty) {
        saveOpeningStockDraft();
        e.preventDefault();
        e.returnValue = 'You have unsaved opening stock items. Are you sure you want to leave or refresh?';
        return e.returnValue;
    }
});

// ==================== CSRF TOKEN (Fixed) ====================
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

const csrfToken = getCookie('csrftoken');

function showLoader(message = 'Please wait...') {
    const loader = document.getElementById('universalLoader');
    if (!loader) return;
    const loaderText = loader.querySelector('.loader-text');
    if (loaderText) {
        loaderText.innerText = message;
    }
    loader.classList.remove('d-none');
    loader.setAttribute('aria-busy', 'true');
}

function hideLoader() {
    const loader = document.getElementById('universalLoader');
    if (!loader) return;
    loader.classList.add('d-none');
    loader.setAttribute('aria-busy', 'false');
}

// Immediately update the POS offline/online product cache after opening stock is saved.
function injectOpeningStockIntoLocalPosCache(openingItems, previousItems = []) {
    if (!Array.isArray(openingItems) || (openingItems.length === 0 && (!Array.isArray(previousItems) || previousItems.length === 0))) return;

    try {
        const tenantId =
            window.POS_CONFIG?.tenantId ||
            window.CURRENT_TENANT_ID ||
            document.querySelector('meta[name="tenant-id"]')?.getAttribute('content') ||
            '';
        const tenantKey = tenantId ? `ep_pos_products_cache_${tenantId}` : 'ep_pos_products_cache';

        let posList = [];
        const raw = localStorage.getItem(tenantKey) || localStorage.getItem('ep_pos_products_cache');
        if (raw) {
            try { posList = JSON.parse(raw); } catch (e) {}
        }
        if (!Array.isArray(posList)) posList = [];

        const posMap = new Map();
        const posNameMap = new Map();
        posList.forEach(product => {
            posMap.set(String(product.id), product);
            const pName = (product.name || product.product_name || '').trim().toLowerCase();
            if (pName && !posNameMap.has(pName)) {
                posNameMap.set(pName, product);
            }
        });

        const batchDeltas = new Map();
        const collectDeltas = (items, direction) => {
            (items || []).forEach(item => {
                const productId = String(item.product_id || '');
                if (!productId || productId === 'null') return;
                const batchNumber = item.batch_number || 'OPENING';
                const key = `${productId}:${batchNumber}`;
                const delta = batchDeltas.get(key) || {
                    productId,
                    productName: item.name || item.product_name || '',
                    batchNumber,
                    quantity: 0,
                    item
                };
                delta.quantity += direction * (parseInt(item.quantity, 10) || 0);
                if (direction > 0) {
                    delta.item = item;
                    delta.productName = item.name || item.product_name || delta.productName;
                }
                batchDeltas.set(key, delta);
            });
        };
        collectDeltas(previousItems, -1);
        collectDeltas(openingItems, 1);

        batchDeltas.forEach(delta => {
            if (delta.quantity === 0) return;
            const item = delta.item;
            const productId = delta.productId;
            const productName = delta.productName;
            const normalizedName = productName ? productName.trim().toLowerCase() : '';

            let existing = posMap.get(productId);
            if (!existing && normalizedName) {
                existing = posNameMap.get(normalizedName);
            }
            if (!existing && delta.quantity < 0) return;

            if (!existing) {
                existing = {
                    id: productId,
                    name: productName,
                    product_name: productName,
                    packing: item.packing || '1',
                    conversion_factor: parseInt(item.conversion_factor, 10) || 1,
                    tax_rate: parseFloat(item.tax_percentage) || 0,
                    schedule: item.schedule_name || '',
                    company: item.company_name || '',
                    content: item.content || item.salt || '',
                    out_of_stock: false,
                    batches: []
                };
                posMap.set(productId, existing);
                if (normalizedName && !posNameMap.has(normalizedName)) {
                    posNameMap.set(normalizedName, existing);
                }
            }

            if (!Array.isArray(existing.batches)) existing.batches = [];
            const batchNumber = delta.batchNumber;
            const batchIndex = existing.batches.findIndex(batch =>
                (batch.batch_no || batch.batch_number) === batchNumber
            );
            const openingQuantity = delta.quantity;
            const mrp = parseFloat(item.mrp) || 0;
            let expiry = 'N/A';
            if (item.expiry_date) {
                const expiryText = String(item.expiry_date).trim();
                const parsedExp = ExpiryDateHelper.parse(expiryText);
                if (parsedExp) {
                    expiry = parsedExp.display.replace('-', '/');
                } else {
                    const parts = expiryText.split('-');
                    if (parts.length >= 2) {
                        if (parts[0].length === 4) {
                            expiry = `${parts[1].padStart(2, '0')}/${parts[0].slice(-2)}`;
                        } else {
                            const month = parts[0].padStart(2, '0');
                            const year = parts[1].length === 2 ? parts[1] : parts[1].slice(-2);
                            expiry = `${month}/${year}`;
                        }
                    }
                }
            }

            if (batchIndex >= 0) {
                const batch = existing.batches[batchIndex];
                batch.stock = Math.max(0, (parseInt(batch.stock, 10) || 0) + openingQuantity);
                batch.expiry = expiry;
                batch.price = mrp;
                batch.mrp_pack = mrp;
            } else if (openingQuantity > 0) {
                existing.batches.push({
                    batch_id: `opening_${productId}_${batchNumber}_${Date.now()}`,
                    batch_no: batchNumber,
                    expiry: expiry,
                    stock: openingQuantity,
                    price: mrp,
                    mrp_pack: mrp
                });
            }
            existing.out_of_stock = !existing.batches.some(batch => (parseInt(batch.stock, 10) || 0) > 0);
        });

        const merged = Array.from(posMap.values());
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
    } catch (e) {
        console.warn('[Opening Stock] Failed to update local POS cache:', e);
    }
}
window.injectOpeningStockIntoLocalPosCache = injectOpeningStockIntoLocalPosCache;

// Save Function
async function saveOpeningStock() {
    if (openingItems.length === 0) {
        return showToast('Please add at least one item', 'error');
    }

    const saveBtn = document.querySelector('.btn-complete');
    if (saveBtn) {
        saveBtn.disabled = true;
        saveBtn.classList.add('disabled');
    }
    showLoader('Saving opening stock...');

    const data = {
        opening_stock_date: document.getElementById('opening_date').value,
        sub_total: parseFloat(document.getElementById('summarySubTotal').textContent.replace(/[^0-9.-]+/g,"") || 0),
        tax_amount: parseFloat(document.getElementById('summaryTax').textContent.replace(/[^0-9.-]+/g,"") || 0),
        total_amount: parseFloat(document.getElementById('summaryGrandTotal').textContent.replace(/[^0-9.-]+/g,"") || 0),
        items: openingItems.map(item => ({
            product_id: item.product_id,
            name: item.product_name || item.name || '',
            batch_number: item.batch_number,
            expiry_date: item.expiry_date,
            quantity: item.quantity,
            purchase_price: item.purchase_price,
            mrp: item.mrp,
            tax_percentage: item.tax_percentage,
            total: item.total
        }))
    };

    const url = window.openingStockSaveUrl || "/opening/stock/entry/";

    try {
        const resp = await fetch(url, {
            method: 'POST',
            silent: true,
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': csrfToken
            },
            body: JSON.stringify(data)
        });

        const result = await resp.json();

        if (result.success) {
            window.__isOpeningStockSubmitting = true;
            window.__openingStockDirty = false;
            let previousItems = [];
            if (isOpeningStockEditMode() && window.__initialOpeningItemsJSON) {
                try {
                    previousItems = JSON.parse(window.__initialOpeningItemsJSON);
                } catch (e) {
                    console.warn('[Opening Stock] Could not read original items for POS cache update:', e);
                }
            }
            injectOpeningStockIntoLocalPosCache(openingItems, previousItems);
            if (typeof OfflineSync !== 'undefined') {
                OfflineSync.preloadProductCache();
            }
            clearOpeningStockDraft();
            hideLoader();
            showToast(`✅ Saved! Voucher: ${result.voucher_number}`, 'success');
            setTimeout(() => window.location.href = "/opening/stock/list/", 1500);
        } else {
            showToast(result.error || 'Failed to save', 'error');
            if (saveBtn) {
                saveBtn.disabled = false;
                saveBtn.classList.remove('disabled');
            }
            hideLoader();
        }
    } catch (e) {
        console.error(e);
        showToast('Server Error', 'error');
        if (saveBtn) {
            saveBtn.disabled = false;
            saveBtn.classList.remove('disabled');
        }
        hideLoader();
    }
}

// ==================== MASTER PRODUCT MEMORY STORE & SEARCH ====================
function getOpeningMasterCacheKey() {
    const tenantId =
        window.CURRENT_TENANT_ID ||
        document.querySelector('meta[name="tenant-id"]')?.getAttribute('content') ||
        '';
    return tenantId ? `ep_master_products_cache_${tenantId}` : 'ep_master_products_cache';
}

function setOpeningMasterMemoryStore(products) {
    _openingMasterMemoryStore = Array.isArray(products) ? products : [];
}
window.setOpeningMasterMemoryStore = setOpeningMasterMemoryStore;

function addProductToOpeningMemoryStore(product) {
    if (!product || !product.id) return;
    const prodId = String(product.id);
    const idx = _openingMasterMemoryStore.findIndex(p => String(p.id) === prodId);
    if (idx >= 0) {
        _openingMasterMemoryStore[idx] = { ..._openingMasterMemoryStore[idx], ...product };
    } else {
        _openingMasterMemoryStore.unshift(product);
    }
    try {
        const key = getOpeningMasterCacheKey();
        localStorage.setItem(key, JSON.stringify(_openingMasterMemoryStore));
        if (key !== 'ep_master_products_cache') {
            localStorage.setItem('ep_master_products_cache', JSON.stringify(_openingMasterMemoryStore));
        }
    } catch (e) {}
}
window.addProductToOpeningMemoryStore = addProductToOpeningMemoryStore;

function loadOpeningMasterMemoryStoreFromStorage() {
    try {
        const key = getOpeningMasterCacheKey();
        const raw = localStorage.getItem(key) || localStorage.getItem('ep_master_products_cache');
        if (raw) {
            const parsed = JSON.parse(raw);
            if (Array.isArray(parsed) && parsed.length > 0) {
                setOpeningMasterMemoryStore(parsed);
                return parsed;
            }
        }
    } catch (e) {}

    if (typeof localforage !== 'undefined') {
        try {
            const store = localforage.createInstance({ name: 'ep_product_cache' });
            store.getItem('master_products').then(cached => {
                if (Array.isArray(cached) && cached.length > 0 && _openingMasterMemoryStore.length === 0) {
                    setOpeningMasterMemoryStore(cached);
                }
            }).catch(() => {});
        } catch (e) {}
    }
    return [];
}

async function preloadOpeningMasterProducts() {
    loadOpeningMasterMemoryStoreFromStorage();
    if (!navigator.onLine) return;
    try {
        const resp = await fetch('/api/products/master-search/?limit=5000&nocache=1', { silent: true });
        if (!resp.ok) return;
        const data = await resp.json();
        const products = Array.isArray(data) ? data : (data?.products || data?.results || []);
        if (products.length > 0) {
            setOpeningMasterMemoryStore(products);
            try {
                const key = getOpeningMasterCacheKey();
                localStorage.setItem(key, JSON.stringify(products));
                if (key !== 'ep_master_products_cache') {
                    localStorage.setItem('ep_master_products_cache', JSON.stringify(products));
                }
            } catch (e) {}
            if (typeof localforage !== 'undefined') {
                const store = localforage.createInstance({ name: 'ep_product_cache' });
                store.setItem('master_products', products).catch(() => {});
            }
        }
    } catch (e) {}
}

function searchOpeningMasterProducts(query, limit = 40) {
    const q = String(query || '').trim().toLowerCase();
    if (!q || _openingMasterMemoryStore.length === 0) return [];
    const prefixMatches = [];
    const containsMatches = [];

    for (let i = 0; i < _openingMasterMemoryStore.length; i++) {
        const p = _openingMasterMemoryStore[i];
        const name = (p.name || p.product_name || '').toLowerCase();
        const salt = (p.salt || '').toLowerCase();
        const company = (p.company_name || p.company || '').toLowerCase();
        if (name.startsWith(q)) {
            prefixMatches.push(p);
        } else if (name.includes(q) || salt.includes(q) || company.includes(q)) {
            containsMatches.push(p);
        }
        if (prefixMatches.length >= limit) break;
    }
    return prefixMatches.concat(containsMatches).slice(0, limit);
}

// ==================== PRODUCT SEARCH WITH KEYBOARD ====================
const searchInput = document.getElementById('newProductSearch');
const resultsDiv = document.getElementById('newSearchResults');

// What the user actually typed (preserved across arrow navigation)
let _userTypedQuery = '';
// Whether we are currently in arrow-preview mode
let _isNavigating = false;

function renderSelectedProductInfo(product) {
    const productInfo = document.getElementById('productInfo');
    if (!productInfo || !product) return;
    const conv = parseInt(product.conversion_factor, 10) || 1;
    const taxRate = product.tax_rate ?? product.tax ?? 5;
    const schedLabel = product.schedule_name ? ` | ${escapeHtml(product.schedule_name)}` : '';
    productInfo.innerHTML = `
        <div class="d-flex justify-content-between align-items-center w-100 py-1" style="background: #f8fafc; padding: 4px 10px; border-radius: 6px; border: 1px solid #e2e8f0; margin-top: 5px;">
            <div id="productInfoText"><i class="fas fa-info-circle text-primary"></i> ${escapeHtml(product.packing || product.product_packing || 'Standard')} | Conv:×${conv} | GST:${taxRate}%${schedLabel}</div>
            <button type="button" class="btn btn-outline-primary btn-sm py-0 px-2 rounded fw-bold" style="font-size:0.7rem; height:20px; line-height:18px;" onclick="openEditProductModal()">
                <i class="fas fa-edit me-1"></i>Edit Product
            </button>
        </div>
    `;
    productInfo.style.display = 'block';
}

function renderOpeningSearchResults(results, emptyMessage = 'No matches.<br>Try Quick Add.') {
    if (!resultsDiv) return;
    currentSearchResults = Array.isArray(results) ? results : [];
    resultsDiv.innerHTML = '';

    if (currentSearchResults.length > 0) {
        const frag = document.createDocumentFragment();
        const activeId = selectedProductForAdd?.id ? String(selectedProductForAdd.id) : null;
        currentSearchResults.forEach((p) => {
            const div = document.createElement('div');
            div.className = 'search-item' + (activeId && String(p.id) === activeId ? ' selected-item' : '');
            const packing = p.packing || p.product_packing || '';
            const comp = p.company_name || p.company || '';
            const meta = p.product_type_name || p.schedule_name || '';
            const taxRate = p.tax_rate ?? p.tax ?? 5;
            const details = [packing, comp, meta, `GST ${taxRate}%`].filter(Boolean);
            div.innerHTML = `<strong>${escapeHtml(p.name || p.product_name || '')}</strong><br><small>${details.map(escapeHtml).join(' • ')}</small>`;
            div.addEventListener('mousedown', e => e.preventDefault());
            div.addEventListener('click', () => selectProductForOpening(p));
            frag.appendChild(div);
        });
        resultsDiv.appendChild(frag);
    } else {
        resultsDiv.innerHTML = `<div class="p-4 text-center text-muted">${emptyMessage}</div>`;
    }
    resultsDiv.style.display = 'block';
}

if (searchInput && resultsDiv) {
    searchInput.addEventListener('input', function () {
        const rawVal = this.value;
        const query = rawVal.trim();

        this.classList.remove('is-invalid');
        _isNavigating = false;
        _userTypedQuery = rawVal;
        searchSelectedIndex = -1;

        if (selectedProductForAdd) {
            const expectedName = (selectedProductForAdd.name || selectedProductForAdd.product_name || '').trim().toLowerCase();
            if (query.toLowerCase() !== expectedName) {
                selectedProductForAdd = null;
                updateExpiryRequirement(null);
                const productInfo = document.getElementById('productInfo');
                if (productInfo) {
                    productInfo.innerHTML = '';
                    productInfo.style.display = 'none';
                }
                syncEntryFieldsLockState();
            }
        }

        clearTimeout(_openingSearchDebounceTimer);
        if (_openingSearchAbortController) {
            _openingSearchAbortController.abort();
            _openingSearchAbortController = null;
        }

        if (query.length < 2) {
            currentSearchResults = [];
            resultsDiv.style.display = 'none';
            return;
        }

        const localMatches = searchOpeningMasterProducts(query, 40);
        if (localMatches.length > 0) {
            renderOpeningSearchResults(localMatches);
        }

        _openingSearchDebounceTimer = setTimeout(async () => {
            if (searchInput.value.trim() !== query) return;

            if (!navigator.onLine) {
                let offlineMatches = localMatches;
                if (offlineMatches.length === 0 && typeof OfflineSync !== 'undefined' && typeof OfflineSync.searchOfflineProducts === 'function') {
                    offlineMatches = await OfflineSync.searchOfflineProducts(query, 'master');
                }
                if (searchInput.value.trim() === query && !_isNavigating) {
                    renderOpeningSearchResults(offlineMatches);
                }
                return;
            }

            try {
                _openingSearchAbortController = new AbortController();
                const resp = await fetch(`/api/products/master-search/?q=${encodeURIComponent(query)}&limit=40`, {
                    silent: true,
                    signal: _openingSearchAbortController.signal
                });
                if (!resp.ok) return;
                const data = await resp.json();
                const remoteMatches = Array.isArray(data) ? data : (data?.products || data?.results || []);
                if (searchInput.value.trim() === query && !_isNavigating) {
                    renderOpeningSearchResults(remoteMatches);
                }
            } catch (e) {
                if (e.name === 'AbortError') return;
                if (localMatches.length === 0) {
                    resultsDiv.innerHTML = `<div class="p-4 text-danger">Search error</div>`;
                    resultsDiv.style.display = 'block';
                }
            }
        }, 200);
    });

    searchInput.addEventListener('focus', function () {
        const query = this.value.trim();
        if (query.length >= 2 && !hasValidSelectedProduct()) {
            const localMatches = searchOpeningMasterProducts(query, 40);
            if (localMatches.length > 0) {
                renderOpeningSearchResults(localMatches);
            }
        }
    });

    document.addEventListener('click', (e) => {
        if (e.target !== searchInput && !resultsDiv.contains(e.target)) {
            resultsDiv.style.display = 'none';
        }
    });
}

function highlightSelected() {
    if (!resultsDiv || !searchInput) return;
    const items = resultsDiv.querySelectorAll('.search-item');
    items.forEach((el, i) => {
        el.classList.toggle('selected', i === searchSelectedIndex);
        if (i === searchSelectedIndex && currentSearchResults[i]) {
            searchInput.value = currentSearchResults[i].name || currentSearchResults[i].product_name || '';
            searchInput.setSelectionRange(searchInput.value.length, searchInput.value.length);
            el.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
        }
    });
}

function exitNavMode() {
    if (!resultsDiv || !searchInput) return;
    _isNavigating = false;
    searchSelectedIndex = -1;
    searchInput.value = _userTypedQuery;
    const len = searchInput.value.length;
    searchInput.setSelectionRange(len, len);
    resultsDiv.querySelectorAll('.search-item').forEach(el => el.classList.remove('selected'));
}

if (searchInput) {
    searchInput.addEventListener('keydown', function(e) {
        const dropdownOpen = Boolean(resultsDiv && resultsDiv.style.display !== 'none');

        if (e.key === 'Tab' && !e.shiftKey) {
            if (!hasValidSelectedProduct()) {
                e.preventDefault();
                requireProductSelection();
            }
            return;
        }

        if (e.key === 'Enter') {
            e.preventDefault();
            if (dropdownOpen && _isNavigating && currentSearchResults[searchSelectedIndex]) {
                selectProductForOpening(currentSearchResults[searchSelectedIndex]);
                return;
            }
            if (dropdownOpen && !_isNavigating && currentSearchResults.length > 0) {
                selectProductForOpening(currentSearchResults[0]);
                return;
            }
            if (hasValidSelectedProduct()) {
                if (resultsDiv) resultsDiv.style.display = 'none';
                const batchEl = document.getElementById('newBatch');
                if (batchEl) {
                    batchEl.focus();
                    batchEl.select();
                }
            } else {
                requireProductSelection();
            }
            return;
        }

        if (!dropdownOpen) return;

        if (e.key === 'ArrowDown') {
            e.preventDefault();
            if (!_isNavigating) {
                _userTypedQuery = searchInput.value;
                _isNavigating = true;
                searchSelectedIndex = -1;
            }
            searchSelectedIndex = Math.min(searchSelectedIndex + 1, currentSearchResults.length - 1);
            highlightSelected();

        } else if (e.key === 'ArrowUp') {
            e.preventDefault();
            if (!_isNavigating) return;
            if (searchSelectedIndex <= 0) {
                exitNavMode();
            } else {
                searchSelectedIndex--;
                highlightSelected();
            }

        } else if (e.key === 'Escape') {
            exitNavMode();
            resultsDiv.style.display = 'none';

        } else if (_isNavigating) {
            exitNavMode();
        }
    });
}

function selectProductForOpening(product) {
    if (!product) return;
    selectedProductForAdd = {
        ...product,
        name: product.name || product.product_name || '',
        product_name: product.product_name || product.name || '',
        tax_rate: product.tax_rate ?? product.tax ?? 5,
        conversion_factor: parseInt(product.conversion_factor, 10) || 1
    };
    _isNavigating = false;
    searchSelectedIndex = -1;
    _userTypedQuery = selectedProductForAdd.name;
    currentSearchResults = [];

    if (searchInput) {
        searchInput.value = selectedProductForAdd.name;
        searchInput.classList.remove('is-invalid');
    }
    const taxEl = document.getElementById('newTax');
    if (taxEl) taxEl.value = selectedProductForAdd.tax_rate;

    // Clear MRP and Purchase Price — user must enter actual opening stock values
    const mrpEl = document.getElementById('newMrp');
    const priceEl = document.getElementById('newPrice');
    if (mrpEl) mrpEl.value = '';
    if (priceEl) priceEl.value = '';

    renderSelectedProductInfo(selectedProductForAdd);
    updateExpiryRequirement(selectedProductForAdd);
    syncEntryFieldsLockState();

    if (resultsDiv) resultsDiv.style.display = 'none';
    updateNewItemTotal();
    const batchEl = document.getElementById('newBatch');
    if (batchEl) {
        batchEl.focus();
        batchEl.select();
    }
}

// Enter key navigation, expiry helpers, delegated table actions & product lock guards
document.addEventListener('DOMContentLoaded', () => {
    ensureEditItemModal();
    preloadOpeningMasterProducts();
    updateNewItemTotal();
    updateExpiryRequirement(selectedProductForAdd);
    syncEntryFieldsLockState();

    // Delegated table Edit / Delete actions (avoids inline onclick per row)
    const tbody = document.getElementById('openingItemsBody');
    if (tbody) {
        tbody.addEventListener('click', (e) => {
            const btn = e.target.closest('button[data-action]');
            if (!btn) return;
            const row = btn.closest('tr[data-idx]');
            if (!row) return;
            const idx = parseInt(row.dataset.idx, 10);
            if (isNaN(idx)) return;
            if (btn.dataset.action === 'edit') {
                window.editOpeningItem(idx);
            } else if (btn.dataset.action === 'delete') {
                window.removeOpeningItem(idx);
            }
        });
    }

    // Lock next entry fields until a product is selected from the search bar
    getNextEntryFieldIds().forEach(id => {
        const el = document.getElementById(id);
        if (!el) return;
        el.addEventListener('mousedown', (e) => {
            if (!hasValidSelectedProduct()) {
                e.preventDefault();
                requireProductSelection();
            }
        });
        el.addEventListener('focus', (e) => {
            if (!hasValidSelectedProduct()) {
                e.preventDefault();
                requireProductSelection();
            }
        });
        el.addEventListener('keydown', (e) => {
            if (!hasValidSelectedProduct() && !(e.key === 'Tab' && e.shiftKey)) {
                e.preventDefault();
                requireProductSelection();
            }
        });
    });

    const addItemBtn = document.querySelector('.btn-add-item');
    if (addItemBtn) {
        addItemBtn.addEventListener('mousedown', (e) => {
            if (!hasValidSelectedProduct()) {
                e.preventDefault();
                requireProductSelection();
            }
        });
        addItemBtn.addEventListener('focus', (e) => {
            if (!hasValidSelectedProduct()) {
                e.preventDefault();
                requireProductSelection();
            }
        });
    }

    // Purchase-entry-identical expiry handling (text auto-formatter vs dropdown selects)
    if (getOpeningExpiryFormat() === 'dropdown') {
        const ySel = document.getElementById('newExpiryYear');
        const mSel = document.getElementById('newExpiryMonth');
        populateExpiryYearSelect(ySel);
        mSel?.addEventListener('change', syncOpeningExpiryHidden);
        ySel?.addEventListener('change', syncOpeningExpiryHidden);

        mSel?.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') {
                e.preventDefault();
                if (!hasValidSelectedProduct()) { requireProductSelection(); return; }
                ySel?.focus();
            }
        });
        ySel?.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') {
                e.preventDefault();
                if (!hasValidSelectedProduct()) { requireProductSelection(); return; }
                const valid = syncOpeningExpiryHidden();
                if (!valid && !isExpiryExemptProduct(selectedProductForAdd)) {
                    showToast('Select both month and year for expiry', 'error');
                    if (!mSel?.value) mSel?.classList.add('is-invalid');
                    if (!ySel?.value) ySel?.classList.add('is-invalid');
                    return;
                }
                const qtyEl = document.getElementById('newQty');
                if (qtyEl) { qtyEl.focus(); qtyEl.select(); }
            }
        });
    } else {
        const expInput = document.getElementById('newExpiryInput');
        if (expInput) {
            ExpiryDateHelper.attachAutoFormatter(expInput, syncOpeningExpiryHidden);
            expInput.addEventListener('keydown', (e) => {
                if (e.key === 'Enter') {
                    e.preventDefault();
                    if (!hasValidSelectedProduct()) { requireProductSelection(); return; }
                    const rawVal = expInput.value.trim();
                    if (!rawVal) {
                        if (isExpiryExemptProduct(selectedProductForAdd)) {
                            const qtyEl = document.getElementById('newQty');
                            if (qtyEl) { qtyEl.focus(); qtyEl.select(); }
                        } else {
                            showToast('Enter expiry date (e.g. 04-26 or 0426)', 'error');
                            expInput.classList.add('is-invalid');
                            expInput.focus();
                        }
                        return;
                    }
                    const parsed = ExpiryDateHelper.parse(rawVal);
                    if (parsed) {
                        expInput.value = parsed.display;
                        syncOpeningExpiryHidden();
                        const qtyEl = document.getElementById('newQty');
                        if (qtyEl) { qtyEl.focus(); qtyEl.select(); }
                    } else {
                        syncOpeningExpiryHidden();
                        showToast('Invalid expiry! Use MM-YY (e.g. 04-26 or type 0426)', 'error');
                        expInput.classList.add('is-invalid');
                        expInput.focus();
                        expInput.select();
                    }
                }
            });
        }
    }

    // Batch -> Expiry Enter flow
    const batchEl = document.getElementById('newBatch');
    if (batchEl) {
        batchEl.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') {
                e.preventDefault();
                if (!hasValidSelectedProduct()) { requireProductSelection(); return; }
                focusOpeningExpiryField();
            }
        });
    }

    // Qty -> MRP -> Price -> Tax -> Add Item Enter flow
    const trailingFields = ['newQty', 'newMrp', 'newPrice', 'newTax'];
    trailingFields.forEach((id, idx) => {
        const el = document.getElementById(id);
        if (!el) return;
        el.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') {
                e.preventDefault();
                if (!hasValidSelectedProduct()) { requireProductSelection(); return; }
                if (idx < trailingFields.length - 1) {
                    const nextEl = document.getElementById(trailingFields[idx + 1]);
                    if (nextEl) {
                        nextEl.focus();
                        nextEl.select();
                    }
                } else {
                    addOpeningItem();
                }
            }
        });
        if (['newQty', 'newPrice', 'newTax'].includes(id)) {
            el.addEventListener('input', updateNewItemTotal);
        }
    });

    // Global key listener (Escape to close dropdown or go back to list)
    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') {
            const openModal = document.querySelector('.modal.show');
            if (openModal) return;
            const resDiv = document.getElementById('newSearchResults');
            if (resDiv && resDiv.style.display !== 'none' && resDiv.children.length > 0) {
                resDiv.style.display = 'none';
                return;
            }
            const backBtn = document.querySelector('.page-header a[href*="opening"]') || document.querySelector('a[href*="opening/stock/list"]');
            if (backBtn) {
                window.location.href = backBtn.href;
            } else {
                window.location.href = '/opening/stock/list/';
            }
        }
    });

    // Auto-calculate purchase price when MRP changes manually
    const mrpInput = document.getElementById('newMrp');
    if (mrpInput) {
        mrpInput.addEventListener('input', () => {
            const mrpVal = parseFloat(mrpInput.value) || 0;
            if (mrpVal > 0) {
                const purPriceInput = document.getElementById('newPrice');
                if (purPriceInput) {
                    purPriceInput.value = (mrpVal * 0.8).toFixed(2);
                }
            }
            updateNewItemTotal();
        });
    }

    // Initialize master add modal
    const masterAddModalEl = document.getElementById('masterAddModal');
    if (masterAddModalEl) {
        masterAddModal = new bootstrap.Modal(masterAddModalEl);

        // Handle nested z-index for masterAddModal
        masterAddModalEl.addEventListener('show.bs.modal', function () {
            masterAddModalEl.style.zIndex = '1070';
            setTimeout(() => {
                const backdrops = document.querySelectorAll('.modal-backdrop');
                if (backdrops.length > 1) {
                    backdrops[backdrops.length - 1].style.zIndex = '1065';
                }
            }, 10);
        });

        masterAddModalEl.addEventListener('hidden.bs.modal', function () {
            if (typeof closeAllQuickSelectDropdowns === 'function') {
                closeAllQuickSelectDropdowns();
            }
            setTimeout(() => {
                if (typeof restoreOpenModalStack === 'function') {
                    restoreOpenModalStack();
                }
            }, 50);
            // Restore overflow on body if quickAddModal is still open
            if (document.getElementById('quickAddModal')?.classList.contains('show')) {
                setTimeout(() => {
                    document.body.classList.add('modal-open');
                }, 100);
            }
        });
    }
});

// ==================== EDIT PRODUCT MODAL LOGIC ====================
window.openEditProductModal = function() {
    if (!selectedProductForAdd) {
        showToast('Select a product first', 'error');
        return;
    }

    const modalEl = document.getElementById('editProductModal');
    if (!modalEl) {
        console.error('[Opening Stock] #editProductModal was not found. Check edit_product_modal.html include.');
        showToast('Edit Product modal not found. Please refresh the page.', 'error');
        return;
    }

    // Bootstrap modals should be direct children of <body> to avoid
    // parent stacking-context / overflow clipping issues.
    if (modalEl.parentElement !== document.body) {
        document.body.appendChild(modalEl);
    }

    const p = selectedProductForAdd;
    const setValue = (id, value) => {
        const el = document.getElementById(id);
        if (el) el.value = value ?? '';
    };

    setValue('editProdId', p.id);
    setValue('editProdName', p.name);
    setValue('editProdPacking', p.packing || '');
    setValue('editProdConv', p.conversion_factor || 1);
    setValue('editProdHsn', p.hsn_code || '');

    const subtitle = document.getElementById('editProdSubtitle');
    if (subtitle) subtitle.textContent = 'Editing: ' + p.name + ' — changes apply instantly';

    const feedback = document.getElementById('editProdFeedback');
    if (feedback) feedback.style.display = 'none';

    const taxSel = document.getElementById('editProdTax');
    if (taxSel) {
        let matched = false;
        Array.from(taxSel.options).forEach(opt => {
            const rate = parseFloat(opt.dataset.rate);
            if (!isNaN(rate) && rate === parseFloat(p.tax_rate ?? p.tax)) {
                taxSel.value = opt.value;
                matched = true;
            }
        });
        if (!matched) taxSel.value = '';
    }

    setValue('editProdSchedule', p.schedule_id || '');
    setValue('editProdCompany', p.company_id || '');

    if (!window.bootstrap || !bootstrap.Modal) {
        console.error('[Opening Stock] Bootstrap Modal JS is not loaded.');
        showToast('Modal library not loaded. Please refresh the page.', 'error');
        return;
    }

    // Initialize once; the show.bs.modal handler above assigns the correct
    // z-index when this is opened over another modal (e.g. OCR).
    bootstrap.Modal.getOrCreateInstance(modalEl, {
        backdrop: true,
        keyboard: true,
        focus: true
    }).show();
};

window.saveEditProduct = async function() {
    const id = document.getElementById('editProdId').value;
    if (!id) return;

    const packing   = document.getElementById('editProdPacking').value.trim();
    const conv      = parseFloat(document.getElementById('editProdConv').value) || 1;
    const taxId     = document.getElementById('editProdTax').value || null;
    const schedId   = document.getElementById('editProdSchedule').value || null;
    const compId    = document.getElementById('editProdCompany').value || null;
    const hsn       = document.getElementById('editProdHsn').value.trim() || null;

    const taxSel    = document.getElementById('editProdTax');
    const selOpt    = taxSel.options[taxSel.selectedIndex];
    const newTaxRate = selOpt && selOpt.dataset.rate ? parseFloat(selOpt.dataset.rate) : null;

    const saveBtn = document.getElementById('editProdSaveBtn');
    saveBtn.disabled = true;
    saveBtn.innerHTML = '<i class="fas fa-spinner fa-spin me-1"></i> Saving...';

    const feedback = document.getElementById('editProdFeedback');

    try {
        const resp = await fetch(`/api/products/quick-add/${id}/`, {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken },
            body: JSON.stringify({
                packing,
                conversion_factor: conv,
                tax_id:     taxId,
                schedule_id: schedId,
                company_id:  compId,
                hsn_code:    hsn,
            })
        });
        const res = await resp.json();

        if (!resp.ok || !res.success) {
            feedback.className = 'alert alert-danger py-2';
            feedback.innerHTML = '<i class="fas fa-exclamation-circle me-1"></i>' + (res.error || 'Could not update product');
            feedback.style.display = 'block';
        } else {
            const schedSel = document.getElementById('editProdSchedule');
            const compSel = document.getElementById('editProdCompany');
            const schedName = (schedSel && schedSel.selectedIndex >= 0 && schedSel.value)
                ? schedSel.options[schedSel.selectedIndex].text.trim()
                : '';
            const compName = (compSel && compSel.selectedIndex >= 0 && compSel.value)
                ? compSel.options[compSel.selectedIndex].text.trim()
                : '';

            // Update in-memory selectedProductForAdd
            selectedProductForAdd.packing = packing;
            selectedProductForAdd.conversion_factor = conv;
            selectedProductForAdd.hsn_code = hsn;
            if (newTaxRate !== null) {
                selectedProductForAdd.tax_rate = newTaxRate;
                selectedProductForAdd.tax = newTaxRate;
            }
            selectedProductForAdd.schedule_id = schedId || null;
            selectedProductForAdd.schedule_name = schedName;
            if (compId) {
                selectedProductForAdd.company_id = compId;
                selectedProductForAdd.company_name = compName;
            }

            // Sync the GST field, expiry requirement & productInfo bar
            const effectiveTax = newTaxRate !== null ? newTaxRate : (selectedProductForAdd.tax_rate ?? 5);
            if (newTaxRate !== null) {
                const taxEl = document.getElementById('newTax');
                if (taxEl) taxEl.value = newTaxRate;
            }
            updateExpiryRequirement(selectedProductForAdd);
            renderSelectedProductInfo(selectedProductForAdd);
            addProductToOpeningMemoryStore(selectedProductForAdd);

            // Sync any existing rows in openingItems for this product
            const editedProdId = String(selectedProductForAdd.id);
            let rowsUpdated = false;
            for (let i = 0; i < openingItems.length; i++) {
                const rowItem = openingItems[i];
                if (String(rowItem.product_id || '') !== editedProdId) continue;
                rowItem.schedule_name = schedName;
                rowItem.conversion_factor = conv;
                rowItem.packing = packing;
                if (newTaxRate !== null) {
                    rowItem.tax_percentage = newTaxRate;
                    const sub = (parseFloat(rowItem.quantity) || 0) * (parseFloat(rowItem.purchase_price) || 0);
                    rowItem.tax_amount = sub * (newTaxRate / 100);
                    rowItem.total = sub + rowItem.tax_amount;
                }
                updateOpeningTableRow(i);
                rowsUpdated = true;
            }
            if (rowsUpdated) {
                window.__openingStockDirty = true;
                updateSummary();
            }

            // Recompute new item total in case tax changed
            updateNewItemTotal();

            showToast(`"${selectedProductForAdd.name}" updated successfully`);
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
};

// ==================== MASTER ADD MODAL LOGIC ====================
window.openMasterAddModal = function(masterType, selectId, title, fieldName) {
    if (typeof closeAllQuickSelectDropdowns === 'function') {
        closeAllQuickSelectDropdowns();
    }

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

    if (masterAddModal) masterAddModal.show();
};

window.submitMasterAdd = async function() {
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
    formData.append('csrfmiddlewaretoken', csrfToken);

    if (masterType === 'product-tax') {
        const taxRateToSend = extraValue || value;
        formData.append('tax_rate', taxRateToSend);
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
            silent: true,
            headers: { 'X-Requested-With': 'XMLHttpRequest' },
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
            if (selectEl.tomselect) {
                selectEl.tomselect.addOption({ value: String(data.id), text: data.name });
                selectEl.tomselect.refreshOptions(false);
                selectEl.tomselect.setValue(String(data.id));
            } else {
                const option = new Option(data.name, data.id, true, true);
                selectEl.add(option);
                selectEl.value = String(data.id);
                
                // Update visual QuickSelect input and clear button using the correct case-sensitive ID
                const visualInput = document.getElementById('qs-input-' + actualSelectId);
                if (visualInput) {
                    visualInput.value = data.name;
                }
                const clearBtn = document.getElementById('qs-clear-' + actualSelectId);
                if (clearBtn) {
                    clearBtn.style.display = 'inline-block';
                }
            }
        }

        if (masterAddModal) masterAddModal.hide();
        if (typeof closeAllQuickSelectDropdowns === 'function') {
            closeAllQuickSelectDropdowns();
        }
        showToast(`${data.name} added successfully`);
    } catch (err) {
        showToast(err.message || 'Save failed', 'error');
    } finally {
        saveBtn.disabled = false;
        saveBtn.innerHTML = '<i class="fas fa-save me-1"></i> Save';
    }
};

// ==================== OPENING STOCK AI OCR SCAN ====================
let _openingOcrSelectedFiles = [];
let _openingOcrParsedItems = [];
let _openingOcrMissingProducts = [];

function openingOcrDragOver(e) {
    e.preventDefault();
    e.stopPropagation();
    const dropZone = document.getElementById('openingOcrDropZone');
    if (dropZone) dropZone.style.background = '#e6fffa';
}

function openingOcrDragLeave(e) {
    e.preventDefault();
    e.stopPropagation();
    const dropZone = document.getElementById('openingOcrDropZone');
    if (dropZone) dropZone.style.background = '#f0fdf9';
}

function openingOcrDrop(e) {
    e.preventDefault();
    e.stopPropagation();
    openingOcrDragLeave(e);
    if (e.dataTransfer && e.dataTransfer.files.length > 0) {
        _openingOcrProcessFiles(Array.from(e.dataTransfer.files));
    }
}

function openingOcrFileSelected(input) {
    if (input && input.files && input.files.length > 0) {
        _openingOcrProcessFiles(Array.from(input.files));
    }
}

async function _openingOcrCompressImage(file) {
    if (!file.type.startsWith('image/') || typeof createImageBitmap !== 'function') {
        return file;
    }

    try {
        const bitmap = await createImageBitmap(file);
        const maxDimension = 1600;
        const scale = Math.min(1, maxDimension / Math.max(bitmap.width, bitmap.height));
        const width = Math.max(1, Math.round(bitmap.width * scale));
        const height = Math.max(1, Math.round(bitmap.height * scale));
        const canvas = document.createElement('canvas');
        canvas.width = width;
        canvas.height = height;
        canvas.getContext('2d').drawImage(bitmap, 0, 0, width, height);
        bitmap.close();

        const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/jpeg', 0.72));
        if (!blob) return file;

        const baseName = file.name.replace(/\.[^.]+$/, '') || 'opening-stock';
        return new File([blob], baseName + '.jpg', {
            type: 'image/jpeg',
            lastModified: file.lastModified
        });
    } catch (error) {
        return file;
    }
}

async function _openingOcrProcessFiles(files) {
    const imageFiles = files.filter(f => f.type.startsWith('image/'));
    if (imageFiles.length === 0) {
        showToast('Please select valid image files (JPG, PNG, etc.)', 'error');
        return;
    }

    const container = document.getElementById('openingOcrSelectedFile');
    if (container) {
        container.innerHTML = '<div class="text-muted"><i class="fas fa-spinner fa-spin me-2"></i>Preparing images...</div>';
        container.classList.remove('d-none');
    }

    _openingOcrSelectedFiles = await Promise.all(imageFiles.map(_openingOcrCompressImage));

    const totalBytes = _openingOcrSelectedFiles.reduce((sum, file) => sum + file.size, 0);
    if (totalBytes > 8 * 1024 * 1024) {
        _openingOcrSelectedFiles = [];
        if (container) container.classList.add('d-none');
        showToast('The selected images are too large. Please select fewer or smaller images.', 'error');
        const parseBtn = document.getElementById('openingOcrParseBtn');
        if (parseBtn) parseBtn.disabled = true;
        return;
    }

    if (container) {
        let html = '<div class="d-flex flex-wrap gap-2">';
        _openingOcrSelectedFiles.forEach((file) => {
            const sizeMB = (file.size / (1024 * 1024)).toFixed(2);
            html += `
                <div class="d-flex align-items-center gap-2 px-3 py-2" style="background:#f0fdfa;border:1px solid #ccfbf1;border-radius:10px;font-size:0.83rem;">
                    <i class="fas fa-file-image text-teal" style="color:#0d9488;"></i>
                    <span class="fw-bold text-dark">${file.name}</span>
                    <span class="text-muted">(${sizeMB} MB)</span>
                </div>
            `;
        });
        html += '</div>';
        container.innerHTML = html;
        container.classList.remove('d-none');
    }

    const parseBtn = document.getElementById('openingOcrParseBtn');
    if (parseBtn) parseBtn.disabled = false;
}

async function submitOpeningOcrParse() {
    if (_openingOcrSelectedFiles.length === 0) return;

    const parseBtn = document.getElementById('openingOcrParseBtn');
    const progress = document.getElementById('openingOcrParseProgress');
    const errDiv = document.getElementById('openingOcrParseError');
    const statusText = document.getElementById('openingOcrProgressStatusText');

    if (parseBtn) parseBtn.disabled = true;
    if (progress) progress.classList.remove('d-none');
    if (errDiv) errDiv.classList.add('d-none');
    if (statusText) statusText.textContent = `AI OCR engine is reading ${_openingOcrSelectedFiles.length} page(s)...`;

    const formData = new FormData();
    _openingOcrSelectedFiles.forEach(file => {
        formData.append('stock_images', file);
    });

    try {
        const response = await fetch('/opening/stock/import/ocr/', {
            method: 'POST',
            headers: {
                'X-CSRFToken': csrfToken
            },
            body: formData
        });

        const text = await response.text();
        let data = {};
        try {
            data = JSON.parse(text);
        } catch (e) {
            if (response.status === 504) {
                throw new Error('Scan request timed out on server (504). Please try uploading a single page or clearer image.');
            }
            if (response.status === 413) {
                throw new Error('The upload was rejected as too large (413). Please select fewer or smaller images.');
            }
            throw new Error(`Server error (${response.status}): Could not process OCR.`);
        }

        if (!data.success) {
            throw new Error(data.error || 'Failed to scan opening stock image.');
        }

        const scansTodayEl = document.getElementById('openingOcrScansToday');
        const maxScansEl = document.getElementById('openingOcrMaxScans');
        if (scansTodayEl && data.scans_today !== undefined) scansTodayEl.textContent = data.scans_today;
        if (maxScansEl && data.max_scans !== undefined) maxScansEl.textContent = data.max_scans;

        _openingOcrParsedItems = data.items || [];
        _openingOcrMissingProducts = data.missing_products || [];

        _openingOcrRenderMissingProducts(_openingOcrMissingProducts);
        _openingOcrRenderPreviewTable(_openingOcrParsedItems);

        // Switch to Step 2
        document.getElementById('openingOcrStep1').classList.add('d-none');
        document.getElementById('openingOcrStep2').classList.remove('d-none');
        document.getElementById('openingOcrBackBtn').style.display = 'block';
        document.getElementById('openingOcrParseBtn').classList.add('d-none');
        document.getElementById('openingOcrConfirmBtn').classList.remove('d-none');

        document.getElementById('openingOcrStep1Ind').classList.remove('active');
        document.getElementById('openingOcrStep2Ind').classList.add('active');

    } catch (err) {
        if (errDiv) {
            document.getElementById('openingOcrParseErrorMsg').textContent = err.message || 'Scanning failed';
            errDiv.classList.remove('d-none');
        }
    } finally {
        if (progress) progress.classList.add('d-none');
        if (parseBtn) parseBtn.disabled = false;
    }
}

function _openingOcrRenderMissingProducts(missing) {
    const bar = document.getElementById('openingOcrMissingProductsBar');
    const list = document.getElementById('openingOcrMissingProductsList');
    if (!bar || !list) return;

    if (!missing || missing.length === 0) {
        bar.classList.add('d-none');
        list.innerHTML = '';
        return;
    }

    let html = '';
    missing.forEach((m, idx) => {
        html += `
            <div class="d-flex align-items-center justify-content-between p-2 rounded" style="background:#fff; border:1px solid #fef3c7;">
                <div>
                    <span class="fw-bold text-dark">${m.product}</span>
                    <span class="text-muted ms-2" style="font-size:0.75rem;">(Qty: ${m.quantity}, MRP: ₹${m.mrp})</span>
                </div>
                <button type="button" class="btn btn-sm btn-outline-warning rounded-pill px-3 py-1" style="font-size:0.78rem; font-weight:600;" onclick="openingOcrQuickAddProduct(${idx})">
                    <i class="fas fa-plus me-1"></i> Quick Add
                </button>
            </div>
        `;
    });

    list.innerHTML = html;
    bar.classList.remove('d-none');
}

function openingOcrQuickAddProduct(missingIdx) {
    const missingItem = _openingOcrMissingProducts[missingIdx];
    if (!missingItem) return;

    const nameInput = document.getElementById('quickName');
    if (nameInput) nameInput.value = missingItem.product;

    window._openingOcrQuickAddMissingIndex = missingIdx;

    const modalEl = document.getElementById('quickAddModal');
    if (modalEl) {
        bootstrap.Modal.getOrCreateInstance(modalEl).show();
    }
}

function _openingOcrAddQuickAddedProduct(product) {
    const missingIdx = window._openingOcrQuickAddMissingIndex;
    window._openingOcrQuickAddMissingIndex = null;

    const missingItem = _openingOcrMissingProducts[missingIdx];
    if (!missingItem) return false;

    const quantity = Number(missingItem.quantity) || 1;
    const purchasePrice = Number(missingItem.purchase_price) || 0;
    const taxPercentage = Number.isFinite(Number(missingItem.tax_percentage))
        ? Number(missingItem.tax_percentage)
        : 5;
    const subtotal = quantity * purchasePrice;
    const total = Number.isFinite(Number(missingItem.total))
        ? Number(missingItem.total)
        : subtotal + (subtotal * taxPercentage / 100);

    _openingOcrParsedItems.push({
        product_id: product.is_offline ? null : product.id,
        name: product.name || product.product_name || missingItem.product,
        batch_number: missingItem.batch_number || 'OPENING',
        expiry_date: missingItem.expiry_date || '',
        quantity: quantity,
        purchase_price: purchasePrice,
        mrp: Number(missingItem.mrp) || 0,
        tax_percentage: taxPercentage,
        total: total
    });

    _openingOcrMissingProducts.splice(missingIdx, 1);
    _openingOcrRenderMissingProducts(_openingOcrMissingProducts);
    _openingOcrRenderPreviewTable(_openingOcrParsedItems);
    return true;
}

function _openingOcrRenderPreviewTable(items) {
    const tbody = document.getElementById('openingOcrPreviewTbody');
    const countEl = document.getElementById('openingOcrItemCount');
    if (!tbody) return;

    tbody.innerHTML = '';
    if (countEl) countEl.textContent = items.length;

    if (items.length === 0) {
        tbody.innerHTML = '<tr><td colspan="10" class="text-center py-4 text-muted">No items to preview.</td></tr>';
        _openingOcrRefreshTotals();
        return;
    }

    items.forEach((item, idx) => {
        const tr = document.createElement('tr');
        tr.innerHTML = `
            <td data-label="#" style="padding:6px;">${idx + 1}</td>
            <td data-label="Medicine Name">
                <input type="text" class="form-control form-control-sm border-0 bg-transparent fw-bold" value="${item.name || ''}" onchange="_openingOcrUpdateItem(${idx}, 'name', this.value)">
            </td>
            <td data-label="Batch No">
                <input type="text" class="form-control form-control-sm text-uppercase" style="width:110px;" value="${item.batch_number || 'OPENING'}" onchange="_openingOcrUpdateItem(${idx}, 'batch_number', this.value)">
            </td>
            <td data-label="Expiry">
                <input type="text" class="form-control form-control-sm" style="width:90px;" placeholder="MM/YY" value="${item.expiry_date || ''}" onchange="_openingOcrUpdateItem(${idx}, 'expiry_date', this.value)">
            </td>
            <td data-label="Qty">
                <input type="number" class="form-control form-control-sm text-center" style="width:70px;" value="${item.quantity || 1}" min="1" onchange="_openingOcrUpdateItem(${idx}, 'quantity', this.value)">
            </td>
            <td data-label="Pur Rate">
                <input type="number" step="0.01" class="form-control form-control-sm text-end" style="width:90px;" value="${item.purchase_price || 0}" onchange="_openingOcrUpdateItem(${idx}, 'purchase_price', this.value)">
            </td>
            <td data-label="MRP">
                <input type="number" step="0.01" class="form-control form-control-sm text-end" style="width:80px;" value="${item.mrp || 0}" onchange="_openingOcrUpdateItem(${idx}, 'mrp', this.value)">
            </td>
            <td data-label="GST%">
                <input type="number" step="0.01" class="form-control form-control-sm text-center" style="width:60px;" value="${item.tax_percentage || 5}" onchange="_openingOcrUpdateItem(${idx}, 'tax_percentage', this.value)">
            </td>
            <td data-label="Total" class="text-end fw-bold text-teal" id="openingOcrRowTotal-${idx}">
                ₹${(item.total || 0).toFixed(2)}
            </td>
            <td>
                <button type="button" class="btn btn-sm btn-link text-danger p-0" onclick="_openingOcrRemoveRow(${idx})" title="Remove item">
                    <i class="fas fa-times"></i>
                </button>
            </td>
        `;
        tbody.appendChild(tr);
    });

    _openingOcrRefreshTotals();
}

function _openingOcrUpdateItem(idx, field, value) {
    const item = _openingOcrParsedItems[idx];
    if (!item) return;

    if (field === 'quantity') {
        item[field] = parseInt(value) || 0;
    } else if (field === 'purchase_price' || field === 'mrp' || field === 'tax_percentage') {
        item[field] = parseFloat(value) || 0.0;
    } else {
        item[field] = value.trim();
    }

    _openingOcrRecalcRow(idx);
    _openingOcrRefreshTotals();
}

function _openingOcrRecalcRow(idx) {
    const item = _openingOcrParsedItems[idx];
    if (!item) return;

    const qty = item.quantity || 0;
    const price = item.purchase_price || 0.0;
    const taxRate = item.tax_percentage || 0.0;

    const subtotal = qty * price;
    const taxAmt = subtotal * (taxRate / 100.0);
    item.total = subtotal + taxAmt;

    const cell = document.getElementById(`openingOcrRowTotal-${idx}`);
    if (cell) {
        cell.textContent = '₹' + item.total.toFixed(2);
    }
}

function _openingOcrRefreshTotals() {
    const totalQty = _openingOcrParsedItems.reduce((s, i) => s + (i.quantity || 0), 0);
    const totalAmt = _openingOcrParsedItems.reduce((s, i) => s + (i.total || 0), 0);
    const totalQtyEl = document.getElementById('openingOcrTotalQty');
    if (totalQtyEl) totalQtyEl.textContent = totalQty;
    const totalAmtEl = document.getElementById('openingOcrTotalAmount');
    if (totalAmtEl) totalAmtEl.textContent = '₹' + totalAmt.toFixed(2);

    const confirmBtn = document.getElementById('openingOcrConfirmBtn');
    if (confirmBtn) {
        confirmBtn.disabled = (_openingOcrParsedItems.length === 0);
    }
}

function _openingOcrRemoveRow(idx) {
    _openingOcrParsedItems.splice(idx, 1);
    _openingOcrRenderPreviewTable(_openingOcrParsedItems);
}

function openingOcrClearAll() {
    if (!confirm('Remove all extracted opening stock items?')) return;
    _openingOcrParsedItems = [];
    _openingOcrRenderPreviewTable([]);
}

function openingOcrGoToStep1() {
    document.getElementById('openingOcrStep2').classList.add('d-none');
    document.getElementById('openingOcrStep1').classList.remove('d-none');
    document.getElementById('openingOcrBackBtn').style.display = 'none';
    document.getElementById('openingOcrConfirmBtn').classList.add('d-none');
    document.getElementById('openingOcrParseBtn').classList.remove('d-none');

    document.getElementById('openingOcrStep2Ind').classList.remove('active');
    document.getElementById('openingOcrStep1Ind').classList.add('active');
}

function ocrConfirmAndLoadOpening() {
    if (_openingOcrParsedItems.length === 0) {
        showToast('No items to load', 'error');
        return;
    }

    _openingOcrParsedItems.forEach(item => {
        const parsedExp = ExpiryDateHelper.parse(String(item.expiry_date || ''));
        const qty = parseFloat(item.quantity) || 1;
        const price = parseFloat(item.purchase_price) || 0;
        const parsedTax = parseFloat(item.tax_percentage);
        const taxPct = Number.isFinite(parsedTax) ? parsedTax : 5;
        const sub = qty * price;
        const taxAmt = sub * (taxPct / 100);

        openingItems.push({
            product_id: item.product_id || null,
            product_name: item.name || item.product_name || '',
            product_type_name: item.product_type_name || '',
            schedule_name: item.schedule_name || '',
            batch_number: (item.batch_number || 'OPENING').toString().trim().toUpperCase(),
            expiry_date: parsedExp ? parsedExp.iso : (item.expiry_date || ''),
            quantity: qty,
            mrp: parseFloat(item.mrp) || 0,
            purchase_price: price,
            tax_percentage: taxPct,
            tax_amount: taxAmt,
            total: item.total ? parseFloat(item.total) : (sub + taxAmt)
        });
    });

    window.__openingStockDirty = true;
    renderOpeningTable();
    updateSummary();

    const modalEl = document.getElementById('openingOcrImportModal');
    if (modalEl) {
        const instance = bootstrap.Modal.getInstance(modalEl);
        if (instance) instance.hide();
    }

    showToast(`Loaded ${_openingOcrParsedItems.length} items into Opening Stock!`, 'success');
}

function resetOpeningOcrModal() {
    _openingOcrSelectedFiles = [];
    _openingOcrParsedItems = [];
    _openingOcrMissingProducts = [];

    const fileInput = document.getElementById('openingStockFile');
    const cameraInput = document.getElementById('openingStockCamera');
    if (fileInput) fileInput.value = '';
    if (cameraInput) cameraInput.value = '';

    const selFileDiv = document.getElementById('openingOcrSelectedFile');
    if (selFileDiv) {
        selFileDiv.innerHTML = '';
        selFileDiv.classList.add('d-none');
    }

    const parseBtn = document.getElementById('openingOcrParseBtn');
    if (parseBtn) parseBtn.disabled = true;

    openingOcrGoToStep1();
}

// Global window mappings
window.openingOcrDragOver = openingOcrDragOver;
window.openingOcrDragLeave = openingOcrDragLeave;
window.openingOcrDrop = openingOcrDrop;
window.openingOcrFileSelected = openingOcrFileSelected;
window.submitOpeningOcrParse = submitOpeningOcrParse;
window.openingOcrQuickAddProduct = openingOcrQuickAddProduct;
window._openingOcrUpdateItem = _openingOcrUpdateItem;
window._openingOcrRemoveRow = _openingOcrRemoveRow;
window.openingOcrClearAll = openingOcrClearAll;
window.openingOcrGoToStep1 = openingOcrGoToStep1;
window.ocrConfirmAndLoadOpening = ocrConfirmAndLoadOpening;
window.resetOpeningOcrModal = resetOpeningOcrModal;

// ==================== AI AUTO-FILL PRODUCT DETAILS ====================
async function aiAutoFillProductDetails() {
    const nameInput = document.getElementById('quickName');
    const name = nameInput ? nameInput.value.trim() : '';

    if (!name) {
        showToast('Please type a medicine name first.', 'error');
        return;
    }

    const btn = document.getElementById('btnAiAutoFill');
    const statusDiv = document.getElementById('aiAutoFillStatus');

    if (btn) btn.disabled = true;
    if (statusDiv) statusDiv.classList.remove('d-none');

    try {
        const response = await fetch('/api/products/ai-autofill/', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': csrfToken
            },
            body: JSON.stringify({ product_name: name })
        });

        const result = await response.json();

        if (!result.success) {
            throw new Error(result.error || 'Failed to auto-fill details.');
        }

        const data = result.data;

        // 1. Fill basic fields
        // Keep original product name intact; only fill if field was empty
        if (nameInput && !nameInput.value.trim() && data.product_name) {
            nameInput.value = data.product_name;
        }
        if (data.packing) document.getElementById('quickPacking').value = data.packing;
        if (data.conversion_factor) document.getElementById('quickConv').value = data.conversion_factor;
        if (data.hsn_code) document.getElementById('quickHsn').value = data.hsn_code;

        // Helper to update custom QuickSelect dropdown
        function updateQuickSelectOption(selectId, valueId, textName) {
            const selectEl = document.getElementById(selectId);
            if (!selectEl || !valueId) return;

            let optionExists = false;
            for (let i = 0; i < selectEl.options.length; i++) {
                if (selectEl.options[i].value == valueId) {
                    optionExists = true;
                    break;
                }
            }

            if (!optionExists && textName) {
                const opt = document.createElement('option');
                opt.value = valueId;
                opt.textContent = textName;
                selectEl.appendChild(opt);
            }

            selectEl.value = valueId;

            const visualInput = document.getElementById('qs-input-' + selectId);
            if (visualInput && textName) {
                visualInput.value = textName;
            }
            const clearBtn = document.getElementById('qs-clear-' + selectId);
            if (clearBtn) {
                clearBtn.style.display = 'inline-block';
            }
        }

        updateQuickSelectOption('quickType', data.type_id, data.type_name);
        updateQuickSelectOption('quickTax', data.tax_id, data.tax_name);
        updateQuickSelectOption('quickSchedule', data.schedule_id, data.schedule_name);
        updateQuickSelectOption('quickContent', data.content_id, data.content_name);
        updateQuickSelectOption('quickCompany', data.company_id, data.company_name);

        showToast('Medicine details auto-filled by AI!', 'success');
    } catch (err) {
        showToast(err.message || 'Error auto-filling details', 'error');
    } finally {
        if (btn) btn.disabled = false;
        if (statusDiv) statusDiv.classList.add('d-none');
    }
}
window.aiAutoFillProductDetails = aiAutoFillProductDetails;