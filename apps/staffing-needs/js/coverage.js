        // Robust split-shift and 3/4-digit time parser with accurate minute-level hour overlap
function isHourInShift(shiftTime, hour) {
    if (!shiftTime || String(shiftTime).trim().toUpperCase() === 'RDO') return false;
    
    // Normalize delimiters and split on spaces or slashes (supports splits)
    const parts = String(shiftTime).replace(/-/g, ' ').split(/[\s\/]+/).filter(Boolean);
    const hourStart = hour * 60;
    const hourEnd = (hour + 1) * 60;

    // Loop through each start-end time pair (e.g., ["0400", "1230"])
    for (let i = 0; i < parts.length; i += 2) {
        const start = parts[i];
        const end = parts[i + 1];
        if (!start || !end) continue;

        if (start.length === 4 && end.length === 4) {
            const startH = parseInt(start.substring(0, 2), 10);
            const startM = parseInt(start.substring(2, 4), 10);
            const endH = parseInt(end.substring(0, 2), 10);
            const endM = parseInt(end.substring(2, 4), 10);

            if (isNaN(startH) || isNaN(startM) || isNaN(endH) || isNaN(endM)) continue;

            const startTotal = startH * 60 + startM;
            const endTotal = endH * 60 + endM;

            if (endTotal < startTotal) { // Shift crosses midnight (e.g., 2200 to 0600)
                if (hourEnd > startTotal || hourStart < endTotal) {
                    return true;
                }
            } else { // Standard daytime shift
                if (startTotal < hourEnd && endTotal > hourStart) {
                    return true;
                }
            }
        }
    }
    return false;
}


        // Real-Time Staff Count Core Function
function getStaffCountPerHour(airport, day, positionFilter, appliedSandbox = true) {
    const hourlyCounts = Array.from({ length: 24 }, () => ({ M: 0, F: 0 }));
    const promotedEmpIds = new Set(rawPromotion.map(p => p.Title));
    let lines = rawSchedule.filter(s => s.Airport_Code === airport);

    // Extract any sandbox-generated lines that don't exist in rawSchedule
    if (appliedSandbox) {
        Object.keys(sandboxAssignments).forEach(empId => {
            const assignment = sandboxAssignments[empId];
            if (assignment && assignment.isGenerated && assignment.Airport_Code === airport) {
                if (positionFilter === "ALL" || String(assignment.Position).toUpperCase() === String(positionFilter).toUpperCase()) {
                    lines.push(assignment);
                }
            }
        });
    }

    lines.forEach(line => {
        let empId = line.Employee_Id; 
        
        if (appliedSandbox) {
            // Promoted employees vacate their existing lines
            if (empId && promotedEmpIds.has(empId)) {
                empId = "";
            }
            // Promoted employees take up assigned sandbox lines
            const assignedPromoEmpId = Object.keys(sandboxAssignments).find(
                k => sandboxAssignments[k] && String(sandboxAssignments[k].ID) === String(line.ID)
            );
            if (assignedPromoEmpId) {
                empId = assignedPromoEmpId;
            }
        } 

        // Skip excluded or missing employees
        if (!empId || excludedEmployeeIds.has(empId)) return; 
        
        let emp = rawRoster.find(r => r.Title === empId);
        if (!emp) return;

        // Filter by position (TSO, LTSO, etc.)
        const linePosition = line.Position || "TSO";
        if (positionFilter !== "ALL" && String(linePosition).toUpperCase() !== String(positionFilter).toUpperCase()) {
            return;
        } 

        const shiftTime = line[day]; // e.g., line["Monday"] -> "0400-1230"
        if (!shiftTime || String(shiftTime).toUpperCase() === 'RDO') return; 

        const sex = String(emp.Sex).toUpperCase();
        for (let h = 0; h < 24; h++) {
            if (isHourInShift(shiftTime, h)) {
                if (sex === 'M') {
                    hourlyCounts[h].M++;
                } else if (sex === 'F') {
                    hourlyCounts[h].F++;
                }
            }
        }
    }); 
    
    return hourlyCounts;
}

        function handleCoverageFilterChange() {
            updateCoverageChart();
        }

        function updateCoverageChart() {
            if (currentTab !== "coverage") return;
            if (coverageTabSubView === "weekly") {
                renderWeeklyMatrix();
                return;
            }

            const day = document.getElementById("coverageDay").value;
            const pos = document.getElementById("coveragePosition").value;

            const counts = getStaffCountPerHour(activeAirport, day, pos, true);

            const hoursLabels = Array.from({ length: 24 }, (_, i) => String(i).padStart(2, '0') + ":00");
            const maleData = counts.map(c => c.M);
            const femaleData = counts.map(c => c.F);

            if (coverageChartInstance) {
                coverageChartInstance.destroy();
            }

            const ctx = document.getElementById('coverageChart').getContext('2d');
            coverageChartInstance = new Chart(ctx, {
                type: 'bar',
                data: {
                    labels: hoursLabels,
                    datasets: [
                        {
                            label: 'Male Officers',
                            data: maleData,
                            backgroundColor: 'rgba(59, 130, 246, 0.75)',
                            borderColor: 'rgb(59, 130, 246)',
                            borderWidth: 1.5,
                            borderRadius: 4
                        },
                        {
                            label: 'Female Officers',
                            data: femaleData,
                            backgroundColor: 'rgba(244, 114, 182, 0.75)',
                            borderColor: 'rgb(244, 114, 182)',
                            borderWidth: 1.5,
                            borderRadius: 4
                        }
                    ]
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    scales: {
                        x: { grid: { display: false } },
                        y: { beginAtZero: true, ticks: { precision: 0 } }
                    },
                    plugins: {
                        legend: { position: 'top', labels: { boxWidth: 15, font: { weight: 'bold', size: 11 } } }
                    }
                }
            });

            const hourlyGrid = document.getElementById("hourlyGrid");
            hourlyGrid.innerHTML = "";

            let isImbalanceDetected = false;
            let gapHours = [];

            for (let h = 0; h < 24; h++) {
                const m = counts[h].M;
                const f = counts[h].F;
                const total = m + f;

                let bg = "bg-slate-50 border-slate-200 text-slate-400";
                let statusText = "Off-Duty";
                const isPeak = h >= 4 && h <= 20;

                if (total > 0) {
                    if (isPeak) {
                        if (m > 0 && f > 0) {
                            bg = "bg-emerald-50 border-emerald-200 text-emerald-800";
                            statusText = "Balanced";
                        } else {
                            bg = "bg-rose-50 border-rose-200 text-rose-800 animate-pulse-subtle";
                            statusText = m === 0 ? "No Males" : "No Females";
                            isImbalanceDetected = true;
                            gapHours.push(String(h).padStart(2, '0') + ":00");
                        }
                    } else {
                        bg = "bg-blue-50 border-blue-200 text-blue-800";
                        statusText = "Staffed";
                    }
                }

                hourlyGrid.innerHTML += `
                    <div class="border rounded-xl p-2.5 text-center flex flex-col justify-between h-20 transition ${bg}">
                        <div class="text-xs font-bold">${h.toString().padStart(2, '0')}:00</div>
                        <div class="text-[11px] font-semibold my-0.5">M:${m} • F:${f}</div>
                        <div class="text-[9px] uppercase tracking-wider font-extrabold ${isPeak && total > 0 && (m === 0 || f === 0) ? 'text-rose-600' : ''}">${statusText}</div>
                    </div>
                `;
            }

            const gapAlert = document.getElementById("coverageGapAlert");
            if (isImbalanceDetected) {
                gapAlert.classList.remove("hidden");
                document.getElementById("coverageGapDetails").innerHTML = `
                    Imbalanced hours on <strong>${day}</strong>: <span class="font-bold underline">${gapHours.join(', ')}</span>. 
                    There are screening roles scheduled, but either male or female staff count is zero, preventing required passenger pat-downs.
                `;
            } else {
                gapAlert.classList.add("hidden");
            }
        }

        function renderWeeklyMatrix() {
            const pos = document.getElementById("coveragePosition").value;
            const tbody = document.getElementById("weeklyMatrixBody");
            tbody.innerHTML = "";

            const weeklyData = {};
            daysList.forEach(day => {
                weeklyData[day] = getStaffCountPerHour(activeAirport, day, pos, true);
            });

            for (let h = 0; h < 24; h++) {
                let trHtml = `<tr class="hover:bg-slate-50">`;
                trHtml += `<td class="p-3 font-bold text-slate-800 bg-slate-100 border-r border-slate-200 text-left sticky left-0 z-10">${String(h).padStart(2, '0')}:00</td>`;

                daysList.forEach(day => {
                    const m = weeklyData[day][h].M;
                    const f = weeklyData[day][h].F;
                    const total = m + f;

                    let bgClass = "bg-white text-slate-400";
                    const isPeak = h >= 4 && h <= 20;

                    if (total > 0) {
                        if (isPeak) {
                            if (m > 0 && f > 0) {
                                bgClass = "bg-emerald-50 hover:bg-emerald-100 text-emerald-800 font-medium";
                            } else {
                                bgClass = "bg-rose-100 hover:bg-rose-200 text-rose-800 font-extrabold";
                            }
                        } else {
                            bgClass = "bg-blue-50 hover:bg-blue-100 text-blue-800";
                        }
                    } else {
                        if (isPeak) {
                            bgClass = "bg-slate-50 text-slate-300 italic";
                        }
                    }

                    trHtml += `<td class="p-3 border-r border-slate-100 ${bgClass}">
                        <div class="font-bold">M:${m} • F:${f}</div>
                        <div class="text-[9px] opacity-70 scale-95">${total === 0 ? '-' : (isPeak && (m === 0 || f === 0) ? 'GAP' : 'OK')}</div>
                    </td>`;
                });

                trHtml += `</tr>`;
                tbody.innerHTML += trHtml;
            }
        }
