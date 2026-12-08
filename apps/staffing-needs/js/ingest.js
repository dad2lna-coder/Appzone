        // Drag & Drop Handlers
        const dropZone = document.getElementById('dropZone');

        ['dragenter', 'dragover'].forEach(eventName => {
            dropZone.addEventListener(eventName, (e) => {
                e.preventDefault();
                dropZone.classList.add('border-blue-500', 'bg-blue-50/20');
            }, false);
        });

        ['dragleave', 'drop'].forEach(eventName => {
            dropZone.addEventListener(eventName, (e) => {
                e.preventDefault();
                dropZone.classList.remove('border-blue-500', 'bg-blue-50/20');
            }, false);
        });

        dropZone.addEventListener('drop', (e) => {
            const dt = e.dataTransfer;
            const files = dt.files;
            handleFiles(files);
        }, false);

function triggerFileInput() {
    const input = document.getElementById('fileInput');
    if (input) {
        input.click();
    }
}

function resetFileInput() {
    const input = document.getElementById('fileInput');
    if (input) input.value = "";
}

function reportReadError(file) {
    const name = file && file.name ? file.name : "that file";
    alert(`Couldn't read ${name}.`);
}

function sheetWords(name) {
    return new Set(String(name).toLowerCase().split(/[^a-z0-9]+/).filter(Boolean));
}

function sheetHas(words, ...needles) {
    return needles.some(word => words.has(word));
}

// When the name has both roster and schedule words, the columns decide.
// "Employee Lines" with Proper_Name/Sex/EOD is a roster. "Staff Schedule" stays a schedule.
function classifySheet(sheetName, keys) {
    const words = sheetWords(sheetName);
    const scheduleName = sheetHas(words, "schedule", "shift", "shifts", "bid", "bids", "line", "lines");
    const rosterName = sheetHas(words, "roster", "employee", "employees", "staff");
    const transitionName = sheetHas(words, "transition", "retire", "retirement", "leave", "departure", "departures");
    const promotionName = sheetHas(words, "promotion", "promo", "promotions", "upgrade", "upgrades");
    const rosterKeys = keys.some(k => k.includes("propername") || k.includes("sex") || k.includes("gender") || k === "eod");
    const scheduleKeys = keys.some(k => k.includes("airportcode") || k.includes("shifttime") || ["sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday"].includes(k));
    const transitionKeys = keys.some(k => k.includes("transitiontype") || k.includes("inboundoutbound") || k.includes("separationdate"));
    const promotionKeys = keys.some(k => k.includes("oldposition") || k.includes("newposition") || k.includes("promoposition"));

    if (scheduleName && rosterName) {
        if (rosterKeys && !scheduleKeys) return "roster";
        if (scheduleKeys && !rosterKeys) return "schedule";
        if (rosterKeys && scheduleKeys) {
            if (sheetHas(words, "schedule", "shift", "shifts", "bid", "bids")) return "schedule";
            return "roster";
        }
        if (sheetHas(words, "schedule", "shift", "shifts", "bid", "bids")) return "schedule";
        return "roster";
    }

    if (scheduleName || (scheduleKeys && !rosterName && !transitionName && !promotionName)) return "schedule";
    if (rosterName || rosterKeys) return "roster";
    if (transitionName || transitionKeys) return "transition";
    if (promotionName || promotionKeys) return "promotion";
    return "";
}

        function handleFileSelect(event) {
            const files = event.target.files;
            handleFiles(files);
        }

        // Main File Router
        function handleFiles(fileList) {
            const files = Array.from(fileList || []);
            resetFileInput();
            if (files.length === 0) return;

            let excelFile = null;
            let csvFiles = [];

            for (let i = 0; i < files.length; i++) {
                const file = files[i];
                const name = file.name.toLowerCase();
                if (name.endsWith('.xlsx') || name.endsWith('.xls')) {
                    excelFile = file;
                } else if (name.endsWith('.csv')) {
                    csvFiles.push(file);
                }
            }

            if (excelFile) {
                parseExcelWorkbook(excelFile);
            } else if (csvFiles.length > 0) {
                parseCSVFiles(csvFiles);
            } else {
                alert("Couldn't read that file. Use an Excel workbook or CSV.");
            }
        }

        // Parse combined Excel Workbook using SheetJS
  function parseExcelWorkbook(file) {
    const reader = new FileReader();
    reader.onerror = function() {
        reportReadError(file);
    };
    reader.onload = function(e) {
        try {
        const data = new Uint8Array(e.target.result);
        const workbook = XLSX.read(data, { type: 'array' });
        
        // Reset our active datasets
        rawRoster = [];
        rawSchedule = [];
        rawTransition = [];
        rawPromotion = [];

        const usedSheets = new Set();

        workbook.SheetNames.forEach(sheetName => {
            const jsonData = XLSX.utils.sheet_to_json(workbook.Sheets[sheetName], { defval: "" });
            if (jsonData.length === 0) return;

            const keys = Object.keys(jsonData[0]).map(k => k.toLowerCase().replace(/[\s\_-]+/g, ''));
            const kind = classifySheet(sheetName, keys);

            if (kind === "roster") rawRoster = jsonData;
            else if (kind === "schedule") rawSchedule = jsonData;
            else if (kind === "transition") rawTransition = jsonData;
            else if (kind === "promotion") rawPromotion = jsonData;
            else return;

            usedSheets.add(sheetName);
        });

        if (usedSheets.size === 0) {
            reportReadError(file);
            return;
        }

        // Index fallback only uses a sheet that was not already classified.
        const takeUnused = (index) => {
            const name = workbook.SheetNames[index];
            if (!name || usedSheets.has(name)) return null;
            usedSheets.add(name);
            return XLSX.utils.sheet_to_json(workbook.Sheets[name], { defval: "" });
        };

        if (rawRoster.length === 0) {
            const rows = takeUnused(0);
            if (rows) rawRoster = rows;
        }
        if (rawSchedule.length === 0) {
            const rows = takeUnused(1);
            if (rows) rawSchedule = rows;
        }
        if (rawTransition.length === 0) {
            const rows = takeUnused(2);
            if (rows) rawTransition = rows;
        }
        if (rawPromotion.length === 0) {
            const rows = takeUnused(3);
            if (rows) rawPromotion = rows;
        }

        validateAndInitializeData();
        } catch (err) {
            reportReadError(file);
        }
    };
    reader.readAsArrayBuffer(file);
}

        // Parse CSVs concurrently
        function parseCSVFiles(files) {
            rawRoster = [];
            rawSchedule = [];
            rawTransition = [];
            rawPromotion = [];

            let filesRead = 0;
            let failed = false;

            const finish = () => {
                filesRead++;
                if (filesRead === files.length && !failed) {
                    validateAndInitializeData();
                }
            };

            for (let i = 0; i < files.length; i++) {
                const file = files[i];
                const reader = new FileReader();
                reader.onerror = function() {
                    failed = true;
                    reportReadError(file);
                    finish();
                };
                reader.onload = function(e) {
                    try {
                    const text = e.target.result;
                    const parsed = parseCsvString(text);

                    if (parsed.length > 0) {
                        const sampleRow = parsed[0];
                        const keys = Object.keys(sampleRow).map(k => k.toLowerCase().replace(/[\s\_-]+/g, ''));
                        const kind = classifySheet(file.name.replace(/\.csv$/i, ""), keys);

                        if (kind === "roster") rawRoster = parsed;
                        else if (kind === "schedule") rawSchedule = parsed;
                        else if (kind === "transition") rawTransition = parsed;
                        else if (kind === "promotion") rawPromotion = parsed;
                    }
                    } catch (err) {
                        failed = true;
                        reportReadError(file);
                    }
                    finish();
                };
                reader.readAsText(file);
            }
        }

        // CSV String Parser (strips UTF-8 BOM if present)
        function parseCsvString(csvText) {
            const cleanText = csvText.replace(/^\uFEFF/, '');
            const lines = [];
            let currentLine = [];
            let inQuotes = false;
            let currentValue = "";

            for (let i = 0; i < cleanText.length; i++) {
                const char = cleanText[i];
                const nextChar = cleanText[i+1];

                if (char === '"') {
                    inQuotes = !inQuotes;
                } else if (char === ',' && !inQuotes) {
                    currentLine.push(currentValue.trim());
                    currentValue = "";
                } else if ((char === '\r' || char === '\n') && !inQuotes) {
                    if (char === '\r' && nextChar === '\n') i++;
                    currentLine.push(currentValue.trim());
                    if (currentLine.join("").length > 0) {
                        lines.push(currentLine);
                    }
                    currentLine = [];
                    currentValue = "";
                } else {
                    currentValue += char;
                }
            }
            if (currentValue || currentLine.length > 0) {
                currentLine.push(currentValue.trim());
                lines.push(currentLine);
            }

            if (lines.length < 2) return [];

            const headers = lines[0].map(h => h.replace(/^\uFEFF/, '').trim());
            const result = [];
            for (let i = 1; i < lines.length; i++) {
                const row = lines[i];
                const obj = {};
                headers.forEach((header, index) => {
                    obj[header] = row[index] || "";
                });
                result.push(obj);
            }
            return result;
        }

        // Data Verification and Core Initialization
        function validateAndInitializeData() {
            rawRoster = normalizeDataset(rawRoster, 'roster');
            rawSchedule = normalizeDataset(rawSchedule, 'schedule');
            rawTransition = normalizeDataset(rawTransition, 'transition');
            rawPromotion = normalizeDataset(rawPromotion, 'promotion');

            processDateFormats();

            let airportsSet = new Set();
            rawSchedule.forEach(s => { if (s.Airport_Code) airportsSet.add(s.Airport_Code); });
            rawRoster.forEach(r => { if (r.Airport) airportsSet.add(r.Airport); });

            airportsList = Array.from(airportsSet).filter(a => a && a !== "#N/A");
            if (airportsList.length === 0) {
                alert("No valid airports found in the data. Please check your sheets.");
                return;
            }

            airportsList.sort();
            activeAirport = airportsList.includes("DAL") ? "DAL" : airportsList[0];

            const filterSelect = document.getElementById("airportFilter");
            filterSelect.innerHTML = "";
            airportsList.forEach(ap => {
                filterSelect.innerHTML += `<option value="${escapeHtml(ap)}">${escapeHtml(ap)}</option>`;
            });
            filterSelect.value = activeAirport;

            document.getElementById("uploadSection").classList.add("hidden");
            document.getElementById("dashboardSection").classList.remove("hidden");
            document.getElementById("airportSelectorContainer").classList.remove("hidden");
            document.getElementById("resetDataBtn").classList.remove("hidden");

            rebuildExclusions();
            resetSandbox();
            updateDashboardView();
        }
