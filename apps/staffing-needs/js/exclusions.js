        // Rebuild Exclusions based on manual overrides + global settings
        function rebuildExclusions() {
            excludedEmployeeIds.clear();
            const excludeNDO = document.getElementById("autoExcludeNDO").checked;
            const excludeInactive = document.getElementById("autoExcludeInactive").checked;

            rawRoster.forEach(emp => {
                const id = emp.Title;
                if (!id) return;

                let shouldExclude = false;
                if (excludeNDO && (String(emp.NDO).trim().toLowerCase() === 'true' || emp.NDO === true)) {
                    shouldExclude = true;
                }
                if (excludeInactive && String(emp.Status).trim().toLowerCase() !== 'active') {
                    shouldExclude = true;
                }

                if (manualExclusions.has(id)) {
                    shouldExclude = true;
                }
                if (manualInclusions.has(id)) {
                    shouldExclude = false;
                }

                if (shouldExclude) {
                    excludedEmployeeIds.add(id);
                }
            });

            document.getElementById("exclusionsBadge").textContent = excludedEmployeeIds.size;
            document.getElementById("summaryExclusionCount").textContent = excludedEmployeeIds.size;
        }

        function renderExclusionDirectory() {
            const tbody = document.getElementById("exclusionsTableBody");
            tbody.innerHTML = "";

            const search = document.getElementById("exclusionSearchInput").value.toLowerCase();
            const rosterInAirport = rawRoster.filter(r => r.Airport === activeAirport);
            document.getElementById("activeAirportExclusionCount").textContent = rosterInAirport.length;

            const filtered = rosterInAirport.filter(r => {
                const name = String(r.Proper_Name || "").toLowerCase();
                const id = String(r.Title || "").toLowerCase();
                const pos = String(r.Position || "").toLowerCase();
                return name.includes(search) || id.includes(search) || pos.includes(search);
            });

            if (filtered.length === 0) {
                tbody.innerHTML = `
                    <tr>
                        <td colspan="7" class="p-4 text-center text-xs text-slate-400">No matching employees found in roster.</td>
                    </tr>
                `;
                return;
            }

            filtered.forEach(emp => {
                const id = emp.Title;
                const isExcluded = excludedEmployeeIds.has(id);
                const isOnDuty = !isExcluded;

                tbody.innerHTML += `
                    <tr class="hover:bg-slate-50 text-xs">
                        <td class="p-3 text-center">
                            <input type="checkbox" ${isOnDuty ? 'checked' : ''} onchange="toggleManualDutyStatus('${id}', this.checked)" class="w-4 h-4 text-blue-600 rounded cursor-pointer">
                        </td>
                        <td class="p-3 font-bold text-slate-900">${id}</td>
                        <td class="p-3 font-semibold text-slate-700">${emp.Proper_Name || 'N/A'}</td>
                        <td class="p-3"><span class="bg-slate-100 text-slate-700 px-2 py-0.5 rounded font-bold">${emp.Position || 'TSO'}</span></td>
                        <td class="p-3">${emp.Sex || '-'}</td>
                        <td class="p-3 font-bold text-slate-500">${emp.NDO || 'False'}</td>
                        <td class="p-3"><span class="px-2 py-0.5 rounded-full text-[10px] font-bold ${String(emp.Status).toLowerCase() === 'active' ? 'bg-emerald-50 text-emerald-700' : 'bg-amber-50 text-amber-700'}">${emp.Status || 'Active'}</span></td>
                    </tr>
                `;
            });
        }

        function toggleManualDutyStatus(id, isChecked) {
            if (isChecked) {
                manualInclusions.add(id);
                manualExclusions.delete(id);
            } else {
                manualExclusions.add(id);
                manualInclusions.delete(id);
            }
            rebuildExclusions();
            updateDashboardView();
        }

        function handleAutoExclusionToggle() {
            rebuildExclusions();
            updateDashboardView();
        }
