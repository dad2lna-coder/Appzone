        // Smart Recommendation Engine (Accepts suggestedLineIds to maintain unique matches)
        function getScheduleRecommendation(empId, targetPosition, suggestedLineIds = new Set()) {
            const emp = rawRoster.find(r => r.Title === empId);
            if (!emp) return null;
            const sex = String(emp.Sex).toUpperCase();

            let candidateLines = rawSchedule.filter(s => s.Airport_Code === activeAirport && String(s.Position).toUpperCase() === String(targetPosition).toUpperCase());

            const transitions = departuresForAirport(activeAirport);
            const departingEmpIds = new Set(transitions.map(t => t.Title));

            candidateLines = candidateLines.filter(line => {
                const isVacant = !line.Employee_Id;
                const isVacancyImminent = line.Employee_Id && departingEmpIds.has(line.Employee_Id);
                return isVacant || isVacancyImminent;
            });

            // Filter out sandbox assignments and globally suggested lines
            candidateLines = candidateLines.filter(line => {
                const isAssigned = Object.values(sandboxAssignments).some(val => val && String(val.ID) === String(line.ID));
                const isSuggested = suggestedLineIds.has(String(line.ID));
                return !isAssigned && !isSuggested;
            });

            if (candidateLines.length === 0) return null;

            const tempSandbox = { ...sandboxAssignments };
            delete tempSandbox[empId];

            function getTempStaffCount(day) {
                const counts = Array.from({ length: 24 }, () => ({ M: 0, F: 0 }));
                const promotedEmpIds = new Set(rawPromotion.map(p => p.Title));
                let lines = rawSchedule.filter(s => s.Airport_Code === activeAirport);

                lines.forEach(line => {
                    let id = line.Employee_Id;
                    if (id && promotedEmpIds.has(id) && tempSandbox[id]) id = "";

                    const assignedPromoId = Object.keys(tempSandbox).find(k => tempSandbox[k] && String(tempSandbox[k].ID) === String(line.ID));
                    if (assignedPromoId) id = assignedPromoId;

                    if (!id || excludedEmployeeIds.has(id)) return;
                    let rosterEmp = rawRoster.find(r => r.Title === id);
                    if (!rosterEmp) return;

                    if (String(line.Position).toUpperCase() !== String(targetPosition).toUpperCase()) return;

                    const shiftTime = line[day];
                    if (!shiftTime || String(shiftTime).toUpperCase() === 'RDO') return;

                    const sSex = String(rosterEmp.Sex).toUpperCase();
                    for (let h = 0; h < 24; h++) {
                        if (isHourInShift(shiftTime, h)) {
                            if (sSex === 'M') counts[h].M++;
                            else if (sSex === 'F') counts[h].F++;
                        }
                    }
                });
                return counts;
            }

            const baselineCounts = {};
            daysList.forEach(day => {
                baselineCounts[day] = getTempStaffCount(day);
            });

            let bestLine = null;
            let maxScore = -1;
            let scoreReason = "";

            candidateLines.forEach(line => {
                let score = 0;
                let resolvedDetails = [];

                daysList.forEach(day => {
                    const shiftTime = line[day];
                    if (!shiftTime || String(shiftTime).toUpperCase() === 'RDO') return;

                    for (let h = 4; h <= 20; h++) {
                        if (isHourInShift(shiftTime, h)) {
                            const m = baselineCounts[day][h].M;
                            const f = baselineCounts[day][h].F;

                            if (sex === 'M' && m === 0 && f > 0) {
                                score += 10;
                                resolvedDetails.push(`${day.substring(0,3)} ${String(h).padStart(2,'0')}:00`);
                            } else if (sex === 'F' && f === 0 && m > 0) {
                                score += 10;
                                resolvedDetails.push(`${day.substring(0,3)} ${String(h).padStart(2,'0')}:00`);
                            } else {
                                score += 1;
                            }
                        }
                    }
                });

                if (score > maxScore) {
                    maxScore = score;
                    bestLine = line;
                    if (resolvedDetails.length > 0) {
                        scoreReason = `Fills operational gaps on: ${Array.from(new Set(resolvedDetails)).slice(0, 3).join(', ')}`;
                    } else {
                        scoreReason = `Provides solid operational coverage overlap.`;
                    }
                }
            });

            return { line: bestLine, reason: scoreReason, score: maxScore };
        }

    // Dynamically generates a brand new schedule line structure based on standard shifts
function generateCustomPromoLine(empId, position) {
    return {
        ID: `GEN-${empId}`,
        Employee_Id: empId,
        Airport_Code: activeAirport,
        Position: position,
        Sunday: "RDO",
        Monday: "0400-1230",     // Standard early shift template
        Tuesday: "0400-1230",
        Wednesday: "0400-1230",
        Thursday: "0400-1230",
        Friday: "0400-1230",
        Saturday: "RDO",
        isGenerated: true
    };
}
    

function renderSandbox() {
    const listContainer = document.getElementById("sandboxEmployeeList");
    listContainer.innerHTML = "";
    
    const showOnlyVacant = document.getElementById("sandboxShowOnlyVacant").checked;
    
    const promoInAirport = rawPromotion.filter(p => {
        const emp = rawRoster.find(r => r.Title === p.Title);
        return emp && emp.Airport === activeAirport;
    });

    if (promoInAirport.length === 0) {
        listContainer.innerHTML = `
            <div class="text-center py-8 text-slate-400 text-xs">
                No promotions listed for ${escapeHtml(activeAirport)}.
            </div>
        `;
        document.getElementById("sandboxActiveHeadcount").textContent = "--";
        document.getElementById("sandboxMaleCount").textContent = "--";
        document.getElementById("sandboxFemaleCount").textContent = "--";
        document.getElementById("sandboxImbalanceList").innerHTML = "";
        return;
    }

    const transitions = departuresForAirport(activeAirport);
    const departingEmpIds = new Set(transitions.map(t => t.Title));
    let suggestedLineIds = new Set();

    promoInAirport.forEach(p => {
        const id = p.Title;
        const emp = rawRoster.find(r => r.Title === id);
        if (!emp) return;

        const currentLine = rawSchedule.find(s => s.Employee_Id === id);
        let currentSchedHtml = "";

        if (currentLine) {
            currentSchedHtml = `
                <div class="bg-slate-50 border border-slate-200 rounded-xl p-3 text-[11px] text-slate-600">
                    <span class="font-bold text-slate-700 block mb-1">
                        <i class="fa-solid fa-id-card-clip text-slate-400 mr-1"></i> Current Schedule Assignment (Pre-Promotion):
                    </span>
                    <div class="grid grid-cols-2 gap-x-4 gap-y-1">
                        <div>Line: <strong>${escapeHtml(currentLine.Bid_Line || 'Unspecified')}</strong></div>
                        <div>Shift: <strong>${escapeHtml(currentLine.Shift_Time || 'Off-Shift')}</strong></div>
                        <div class="col-span-2">RDO Days: <strong class="text-blue-600">${escapeHtml(currentLine.RDO || 'None')}</strong></div>
                    </div>
                </div>
            `;
        } else {
            currentSchedHtml = `
                <div class="bg-slate-50 border border-slate-150 rounded-xl p-2.5 text-[11px] text-slate-400 italic">
                    No active pre-promotion schedule found.
                </div>
            `;
        }

        const targetPos = p.New_Position || "LTSO";
        const rec = getScheduleRecommendation(id, targetPos, suggestedLineIds);
        let recHtml = "";

        if (rec && rec.line) {
            suggestedLineIds.add(String(rec.line.ID));
            recHtml = `
                <div class="bg-emerald-50 border border-emerald-200 rounded-xl p-3 flex flex-col sm:flex-row justify-between items-start sm:items-center gap-3">
                    <div class="text-[11px] text-emerald-800 leading-relaxed">
                        <span class="font-bold block text-emerald-900"><i class="fa-solid fa-wand-magic-sparkles"></i> Optimal Shift Recommendation:</span>
                        Line: <strong>${escapeHtml(rec.line.Bid_Line)}</strong> (${escapeHtml(rec.line.Shift_Time)}) • RDO: ${escapeHtml(rec.line.RDO)}<br>
                        <span class="text-emerald-700 text-[10px] italic">${escapeHtml(rec.reason)}</span>
                    </div>
                    <button type="button" data-emp-id="${escapeHtml(id)}" data-line-id="${escapeHtml(rec.line.ID)}" onclick="applySandboxRecommendation(this.dataset.empId, this.dataset.lineId)" class="bg-emerald-600 hover:bg-emerald-700 text-white font-bold text-[10px] px-3 py-1.5 rounded shadow-sm transition whitespace-nowrap">
                        Apply Suggested Shift
                    </button>
                </div>
            `;
        } else {
            recHtml = `
                <div class="bg-slate-100 rounded-xl p-3 text-[11px] text-slate-500 italic">
                    No vacant matching shifts found to resolve coverage gaps.
                </div>
            `;
        }

        let targetLines = rawSchedule.filter(s => s.Airport_Code === activeAirport && String(s.Position).toUpperCase() === String(targetPos).toUpperCase());

        if (showOnlyVacant) {
            targetLines = targetLines.filter(line => {
                const isVacant = !line.Employee_Id;
                const isVacancyImminent = line.Employee_Id && departingEmpIds.has(line.Employee_Id);
                return isVacant || isVacancyImminent;
            });
        }

        // Dropdown HTML Generation including the fallback "GENERATE-NEW" Option
        let selectHtml = `
            <div class="space-y-1.5 w-full sm:w-80">
                <label class="text-[11px] font-bold text-slate-500 uppercase tracking-wider block">Assign Promotion Line:</label>
                <select data-emp-id="${escapeHtml(id)}" onchange="handleSandboxSelectionChange(this.dataset.empId, this.value)" class="w-full bg-white border border-slate-200 rounded-lg px-3 py-2 text-xs font-semibold text-slate-700 outline-none focus:ring-2 focus:ring-blue-500 cursor-pointer">
                    <option value="">-- Click to Select Line --</option>
                    <option value="GENERATE-NEW" ${sandboxAssignments[id] && String(sandboxAssignments[id].ID) === 'GEN-' + id ? 'selected' : ''}>
                        ✨ Generate New ${escapeHtml(targetPos)} Line (0400-1230 M-F)
                    </option>
        `;

        targetLines.forEach(line => {
            const isTakenInSandbox = Object.values(sandboxAssignments).some(val => val && String(val.ID) === String(line.ID));
            const isCurrentlySelected = sandboxAssignments[id] && String(sandboxAssignments[id].ID) === String(line.ID);
            const currentLineOwnerId = line.Employee_Id;
            let tag = "";

            if (!currentLineOwnerId) {
                tag = " [VACANT]";
            } else if (departingEmpIds.has(currentLineOwnerId)) {
                const owner = rawRoster.find(r => r.Title === currentLineOwnerId);
                const ownerName = owner ? owner.Proper_Name : currentLineOwnerId;
                tag = ` [VACANCY IMMINENT - ${ownerName} leaving]`;
            } else {
                const owner = rawRoster.find(r => r.Title === currentLineOwnerId);
                const ownerName = owner ? owner.Proper_Name : currentLineOwnerId;
                tag = ` [OCCUPIED - ${ownerName}]`;
            }

            let label = `${line.Bid_Line || 'Line'} (${line.Shift_Time || 'Off-Shift'}) • RDO: ${line.RDO || 'TBD'}${tag}`;

            selectHtml += `
                <option value="${escapeHtml(line.ID)}" ${isCurrentlySelected ? 'selected' : ''} ${isTakenInSandbox && !isCurrentlySelected ? 'disabled' : ''}>
                    ${escapeHtml(label)}
                </option>
            `;
        });

        selectHtml += `
                </select>
            </div>
        `;

        listContainer.innerHTML += `
            <div class="bg-white border border-slate-150 rounded-2xl p-5 hover:shadow-md transition space-y-4">
                <div class="flex flex-col sm:flex-row justify-between items-start sm:items-center gap-4 border-b border-slate-100 pb-3">
                    <div class="flex gap-3 items-center">
                        <div class="w-10 h-10 rounded-full bg-slate-100 flex items-center justify-center text-slate-600 font-extrabold text-sm">
                            ${emp.Sex === 'M' ? '<i class="fa-solid fa-mars text-blue-500 text-lg"></i>' : '<i class="fa-solid fa-venus text-pink-500 text-lg"></i>'}
                        </div>
                        <div>
                            <h4 class="font-bold text-slate-900 text-sm">${escapeHtml(emp.Proper_Name)}</h4>
                            <p class="text-xs text-slate-400">ID: <span class="font-semibold text-slate-600">${escapeHtml(id)}</span> • Role: <span class="font-bold text-blue-600 bg-blue-50 px-1.5 py-0.5 rounded text-[10px]">${escapeHtml(targetPos)}</span></p>
                        </div>
                    </div>
                    <div class="text-[11px] text-slate-500 grid grid-cols-2 gap-x-4 gap-y-0.5 bg-slate-50 py-1.5 px-3 rounded-lg border border-slate-100">
                        <div>Entry Date (EOD): <strong class="text-slate-700">${escapeHtml(emp.EOD || 'TBD')}</strong></div>
                        <div>SCD Date: <strong class="text-slate-700">${escapeHtml(emp.SCD || 'TBD')}</strong></div>
                    </div>
                </div>
                <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
                    ${currentSchedHtml}
                    ${selectHtml}
                </div>
                ${recHtml}
            </div>
        `;
    });

    updateSandboxSummary();
}


        function updateSandboxSummary() {
            const day = "Monday";

            const rosterInAirport = rawRoster.filter(r => r.Airport === activeAirport);
            const activeInAirport = rosterInAirport.filter(r => !excludedEmployeeIds.has(r.Title));

            document.getElementById("sandboxActiveHeadcount").textContent = activeInAirport.length;

            const m = activeInAirport.filter(r => r.Sex === 'M').length;
            const f = activeInAirport.filter(r => r.Sex === 'F').length;
            document.getElementById("sandboxMaleCount").textContent = m;
            document.getElementById("sandboxFemaleCount").textContent = f;

            const counts = getStaffCountPerHour(activeAirport, day, "ALL", true);
            const imbalanceList = document.getElementById("sandboxImbalanceList");
            imbalanceList.innerHTML = "";

            let gaps = [];
            for (let h = 4; h <= 20; h++) {
                const male = counts[h].M;
                const female = counts[h].F;
                const total = male + female;
                if (total > 0 && (male === 0 || female === 0)) {
                    gaps.push(String(h).padStart(2, '0') + ":00");
                }
            }

            if (gaps.length === 0) {
                imbalanceList.innerHTML = `
                    <span class="bg-emerald-50 text-emerald-800 text-[10px] font-bold px-2 py-1 rounded-full border border-emerald-200">
                        <i class="fa-solid fa-circle-check"></i> Balanced
                    </span>
                `;
            } else {
                gaps.forEach(gap => {
                    imbalanceList.innerHTML += `
                        <span class="bg-rose-100 text-rose-800 text-[10px] font-bold px-2 py-1 rounded border border-rose-200">
                            ${gap}
                        </span>
                    `;
                });
            }
        }

        function applySandboxRecommendation(empId, lineId) {
            handleSandboxSelectionChange(empId, lineId);
        }

        function handleSandboxSelectionChange(empId, lineId) {
    if (!lineId) {
        delete sandboxAssignments[empId];
    } else if (lineId === "GENERATE-NEW") {
        // Find the employee's target promotion details
        const promo = rawPromotion.find(p => p.Title === empId);
        const emp = rawRoster.find(r => r.Title === empId);
        const targetPos = promo ? (promo.New_Position || "LTSO") : (emp ? emp.Position : "LTSO");
        
        // Save the dynamically generated line into the sandbox state
        sandboxAssignments[empId] = generateCustomPromoLine(empId, targetPos);
    } else {
        const line = rawSchedule.find(s => String(s.ID) === String(lineId));
        sandboxAssignments[empId] = line;
    }
    renderSandbox();
    updateDashboardView();
}


        // Resets the Sandbox Assignment values
        function resetSandbox() {
            sandboxAssignments = {};
            renderSandbox();
            updateDashboardView();
        }
