        // Raw Database Sheet Viewer functions
        function switchExplorerTable(tableName) {
            currentExplorerTable = tableName;
            const btnIds = ["roster", "schedule", "transition", "promotion"];
            btnIds.forEach(id => {
                const btn = document.getElementById(`expTab-${id}`);
                if (id === tableName) {
                    btn.className = "px-4 py-2 rounded-lg text-xs font-bold transition bg-slate-900 text-white shadow";
                } else {
                    btn.className = "px-4 py-2 rounded-lg text-xs font-bold transition text-slate-500 hover:text-slate-800 hover:bg-slate-100";
                }
            });
            renderRawExplorer();
        }

        function renderRawExplorer() {
            const header = document.getElementById("explorerTableHeader");
            const body = document.getElementById("explorerTableBody");
            const countTag = document.getElementById("explorerCount");
            const filterTag = document.getElementById("explorerActiveFilter");

            header.innerHTML = "";
            body.innerHTML = "";

            let targetDataset = [];
            if (currentExplorerTable === "roster") targetDataset = rawRoster;
            else if (currentExplorerTable === "schedule") targetDataset = rawSchedule;
            else if (currentExplorerTable === "transition") targetDataset = rawTransition;
            else if (currentExplorerTable === "promotion") targetDataset = rawPromotion;

            let filteredData = [];
            if (currentExplorerTable === "roster") {
                filteredData = targetDataset.filter(r => r.Airport === activeAirport);
                filterTag.textContent = `Airport: ${activeAirport}`;
            } else if (currentExplorerTable === "schedule") {
                filteredData = targetDataset.filter(s => s.Airport_Code === activeAirport);
                filterTag.textContent = `Airport_Code: ${activeAirport}`;
            } else if (currentExplorerTable === "transition") {
                filteredData = targetDataset.filter(t => t.From_Department === activeAirport);
                filterTag.textContent = `From_Department: ${activeAirport}`;
            } else if (currentExplorerTable === "promotion") {
                filteredData = targetDataset.filter(p => {
                    const emp = rawRoster.find(r => r.Title === p.Title);
                    return emp && emp.Airport === activeAirport;
                });
                filterTag.textContent = `Airport: ${activeAirport}`;
            }

            const searchVal = document.getElementById("explorerSearch").value.toLowerCase();
            if (searchVal) {
                filteredData = filteredData.filter(row => {
                    return Object.values(row).some(val => String(val).toLowerCase().includes(searchVal));
                });
            }

            countTag.textContent = `Showing ${filteredData.length} records`;

            if (filteredData.length === 0) {
                header.innerHTML = `<tr><th class="p-3">Notice</th></tr>`;
                body.innerHTML = `<tr><td class="p-6 text-center text-xs text-slate-400">No data found matching current filters.</td></tr>`;
                return;
            }

            const firstRow = filteredData[0];
            const columns = Object.keys(firstRow);

            let headerHtml = "<tr>";
            columns.forEach(col => {
                headerHtml += `<th class="p-3 text-slate-500 font-bold uppercase tracking-wider">${escapeHtml(col)}</th>`;
            });
            headerHtml += "</tr>";
            header.innerHTML = headerHtml;

            filteredData.forEach(row => {
                let rowHtml = `<tr class="hover:bg-slate-50">`;
                columns.forEach(col => {
                    let val = row[col];
                    if (val === undefined || val === null) val = "";
                    rowHtml += `<td class="p-3 border-b border-slate-100 max-w-[200px] truncate text-slate-700" title="${escapeHtml(val)}">${escapeHtml(val)}</td>`;
                });
                rowHtml += `</tr>`;
                body.innerHTML += rowHtml;
            });
        }

        function filterExplorerTable() {
            renderRawExplorer();
        }
