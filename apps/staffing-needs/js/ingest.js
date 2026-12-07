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

        function handleFileSelect(event) {
            const files = event.target.files;
            handleFiles(files);
        }

        // Main File Router
        function handleFiles(files) {
            if (files.length === 0) return;

            let excelFile = null;
            let csvFiles = [];

            for (let i = 0; i < files.length; i++) {
                const file = files[i];
                if (file.name.endsWith('.xlsx') || file.name.endsWith('.xls')) {
                    excelFile = file;
                } else if (file.name.endsWith('.csv')) {
                    csvFiles.push(file);
                }
            }

            if (excelFile) {
                parseExcelWorkbook(excelFile);
            } else if (csvFiles.length > 0) {
                parseCSVFiles(csvFiles);
            }
        }

        // Parse combined Excel Workbook using SheetJS
  function parseExcelWorkbook(file) {
    const reader = new FileReader();
    reader.onload = function(e) {
        const data = new Uint8Array(e.target.result);
        const workbook = XLSX.read(data, { type: 'array' });
        
        // Reset our active datasets
        rawRoster = [];
        rawSchedule = [];
        rawTransition = [];
        rawPromotion = [];

        workbook.SheetNames.forEach(sheetName => {
            const lName = sheetName.toLowerCase();
            const jsonData = XLSX.utils.sheet_to_json(workbook.Sheets[sheetName], { defval: "" });
            if (jsonData.length === 0) return;

            // Extract the first row's keys to inspect the columns
            const keys = Object.keys(jsonData[0]).map(k => k.toLowerCase().replace(/[\s\_-]+/g, ''));

            // 1. ROSTER Matching (looks for proper name, gender/sex, or entry date EOD)
            if (lName.includes('roster') || lName.includes('staff') || lName.includes('employee') || 
                keys.some(k => k.includes('propername') || k.includes('sex') || k.includes('gender') || k === 'eod')) {
                rawRoster = jsonData;
            } 
            // 2. SCHEDULE Matching (looks for airport code, shift times, or daily column schedules)
            else if (lName.includes('schedule') || lName.includes('shift') || lName.includes('line') || lName.includes('bid') ||
                     keys.some(k => k.includes('airportcode') || k.includes('shifttime') || k === 'monday' || k === 'tuesday')) {
                rawSchedule = jsonData;
            } 
            // 3. TRANSITION Matching (looks for departures, retirees, or inbound/outbound flags)
            else if (lName.includes('transition') || lName.includes('retire') || lName.includes('leave') || lName.includes('departure') ||
                     keys.some(k => k.includes('transitiontype') || k.includes('inboundoutbound') || k.includes('separationdate'))) {
                rawTransition = jsonData;
            } 
            // 4. PROMOTION Matching (looks for new/old job positions or promo details)
            else if (lName.includes('promotion') || lName.includes('promo') || lName.includes('upgrade') ||
                     keys.some(k => k.includes('oldposition') || k.includes('newposition') || k.includes('promoposition'))) {
                rawPromotion = jsonData;
            }
        });

        // Smart Sequential Index Fallback if any sheet is still empty
        const unmatchedSheets = workbook.SheetNames.filter(name => {
            const lName = name.toLowerCase();
            return !lName.includes('roster') && !lName.includes('schedule') && 
                   !lName.includes('transition') && !lName.includes('promotion');
        });

        if (rawRoster.length === 0 && workbook.SheetNames[0]) {
            rawRoster = XLSX.utils.sheet_to_json(workbook.Sheets[workbook.SheetNames[0]], { defval: "" });
        }
        if (rawSchedule.length === 0 && workbook.SheetNames[1]) {
            rawSchedule = XLSX.utils.sheet_to_json(workbook.Sheets[workbook.SheetNames[1]], { defval: "" });
        }
        if (rawTransition.length === 0 && workbook.SheetNames[2]) {
            rawTransition = XLSX.utils.sheet_to_json(workbook.Sheets[workbook.SheetNames[2]], { defval: "" });
        }
        if (rawPromotion.length === 0 && workbook.SheetNames[3]) {
            rawPromotion = XLSX.utils.sheet_to_json(workbook.Sheets[workbook.SheetNames[3]], { defval: "" });
        }

        validateAndInitializeData();
    };
    reader.readAsArrayBuffer(file);
}

        // Parse CSVs concurrently
        function parseCSVFiles(files) {
            let filesRead = 0;

            for (let i = 0; i < files.length; i++) {
                const file = files[i];
                const reader = new FileReader();
                reader.onload = function(e) {
                    const text = e.target.result;
                    const parsed = parseCsvString(text);

                    if (parsed.length > 0) {
                        const sampleRow = parsed[0];
                        const keys = Object.keys(sampleRow);

                        if (keys.some(k => k.toLowerCase().includes('proper_name') || k.toLowerCase().includes('sex'))) {
                            rawRoster = parsed;
                        } else if (keys.some(k => k.toLowerCase().includes('airport_code') || keys.some(day => ['monday', 'tuesday', 'wednesday'].includes(day.toLowerCase())))) {
                            rawSchedule = parsed;
                        } else if (keys.some(k => k.toLowerCase().includes('transition_type') || k.toLowerCase().includes('inbound_outbound'))) {
                            rawTransition = parsed;
                        } else if (keys.some(k => k.toLowerCase().includes('old_position') || k.toLowerCase().includes('new_position'))) {
                            rawPromotion = parsed;
                        }
                    }

                    filesRead++;
                    if (filesRead === files.length) {
                        validateAndInitializeData();
                    }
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
                filterSelect.innerHTML += `<option value="${ap}">${ap}</option>`;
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
