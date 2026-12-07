        function updateKPIs() {
            document.getElementById("overviewAirportName").textContent = activeAirport;

            const rosterInAirport = rawRoster.filter(r => r.Airport === activeAirport);
            const activeInAirport = rosterInAirport.filter(r => !excludedEmployeeIds.has(r.Title));
            document.getElementById("kpiActiveRoster").textContent = activeInAirport.length;

            const m = activeInAirport.filter(r => String(r.Sex).toUpperCase() === 'M').length;
            const f = activeInAirport.filter(r => String(r.Sex).toUpperCase() === 'F').length;
            document.getElementById("kpiRosterBreakdown").textContent = `${m} Male / ${f} Female (On-Duty)`;

            const schedInAirport = rawSchedule.filter(s => s.Airport_Code === activeAirport);
            document.getElementById("kpiScheduledLines").textContent = schedInAirport.length;

            const tso = schedInAirport.filter(s => String(s.Position).toUpperCase() === 'TSO').length;
            const ltso = schedInAirport.filter(s => String(s.Position).toUpperCase() === 'LTSO').length;
            const stso = schedInAirport.filter(s => String(s.Position).toUpperCase() === 'STSO').length;
            document.getElementById("kpiPositionBreakdown").textContent = `${tso} TSO / ${ltso} LTSO / ${stso} STSO`;

            const promoInAirport = rawPromotion.filter(p => {
                const emp = rawRoster.find(r => r.Title === p.Title);
                return emp && emp.Airport === activeAirport;
            });
            document.getElementById("kpiPendingPromotions").textContent = promoInAirport.length;
            document.getElementById("promoBadge").textContent = promoInAirport.length;
            if (promoInAirport.length > 0) {
                document.getElementById("promoBadge").classList.remove("hidden");
            } else {
                document.getElementById("promoBadge").classList.add("hidden");
            }

            const vacInAirport = rawTransition.filter(t => t.From_Department === activeAirport && String(t.Inbound_Outbound).toLowerCase() === 'outbound');
            document.getElementById("kpiFutureVacancies").textContent = vacInAirport.length;
            document.getElementById("vacancyBadge").textContent = vacInAirport.length;
            if (vacInAirport.length > 0) {
                document.getElementById("vacancyBadge").classList.remove("hidden");
            } else {
                document.getElementById("vacancyBadge").classList.add("hidden");
            }
        }

        function renderAlerts() {
            const alertsContainer = document.getElementById("alertsContainer");
            alertsContainer.innerHTML = "";

            const checkDays = ["Monday", "Friday", "Sunday"];
            let alerts = [];

            checkDays.forEach(day => {
                const counts = getStaffCountPerHour(activeAirport, day, "ALL", true);
                let gapHoursM = [];
                let gapHoursF = [];

                for (let h = 4; h <= 20; h++) {
                    const m = counts[h].M;
                    const f = counts[h].F;
                    const total = m + f;
                    if (total > 0) {
                        if (m === 0 && f > 0) gapHoursM.push(String(h).padStart(2, '0') + ":00");
                        if (f === 0 && m > 0) gapHoursF.push(String(h).padStart(2, '0') + ":00");
                    }
                }

                if (gapHoursM.length > 0) {
                    alerts.push({
                        type: 'danger',
                        msg: `<strong>${day} Shift Alert:</strong> Missing <strong>Male Officers</strong> during peak hours (${gapHoursM.join(', ')}). Cannot conduct male passenger pat-downs.`
                    });
                }
                if (gapHoursF.length > 0) {
                    alerts.push({
                        type: 'danger',
                        msg: `<strong>${day} Shift Alert:</strong> Missing <strong>Female Officers</strong> during peak hours (${gapHoursF.join(', ')}). Cannot conduct female passenger pat-downs.`
                    });
                }
            });

            const unplacedCount = rawPromotion.filter(p => {
                const emp = rawRoster.find(r => r.Title === p.Title);
                return emp && emp.Airport === activeAirport && !sandboxAssignments[p.Title];
            }).length;

            if (unplacedCount > 0) {
                alerts.push({
                    type: 'warning',
                    msg: `<strong>Promotion Scheduling:</strong> There are <strong>${unplacedCount}</strong> promoted officers at ${activeAirport} who have not yet been assigned to a target schedule line.`
                });
            }

            if (alerts.length === 0) {
                alertsContainer.innerHTML = `
                    <div class="bg-emerald-50 border border-emerald-100 text-emerald-800 text-xs p-4 rounded-xl flex items-center gap-2">
                        <i class="fa-solid fa-circle-check text-emerald-500 text-lg"></i>
                        <div>All operational screening hours (0400–2030) are balanced and staffed by both genders. Excellent!</div>
                    </div>
                `;
            } else {
                alerts.forEach(alert => {
                    let bg = "bg-red-50 border-red-100 text-red-800";
                    let icon = "fa-solid fa-triangle-exclamation text-red-500";
                    if (alert.type === 'warning') {
                        bg = "bg-amber-50 border-amber-100 text-amber-800";
                        icon = "fa-solid fa-circle-exclamation text-amber-500";
                    }
                    alertsContainer.innerHTML += `
                        <div class="border rounded-xl p-3.5 text-xs flex gap-2.5 ${bg}">
                            <div class="mt-0.5"><i class="${icon} text-lg"></i></div>
                            <div class="leading-relaxed">${alert.msg}</div>
                        </div>
                    `;
                });
            }
        }

        function renderGenderRatio() {
            const container = document.getElementById("genderRatioBars");
            container.innerHTML = "";

            const rosterInAirport = rawRoster.filter(r => r.Airport === activeAirport);
            const activeInAirport = rosterInAirport.filter(r => !excludedEmployeeIds.has(r.Title));
            const total = activeInAirport.length;

            if (total === 0) {
                container.innerHTML = `<p class="text-xs text-slate-400 text-center">No active roster staff.</p>`;
                return;
            }

            const m = activeInAirport.filter(r => String(r.Sex).toUpperCase() === 'M').length;
            const f = activeInAirport.filter(r => String(r.Sex).toUpperCase() === 'F').length;

            const pctM = Math.round((m / total) * 100) || 0;
            const pctF = Math.round((f / total) * 100) || 0;

            container.innerHTML = `
                <div class="space-y-4">
                    <div class="space-y-1.5">
                        <div class="flex justify-between text-xs font-semibold">
                            <span class="text-blue-600 flex items-center gap-1"><i class="fa-solid fa-mars"></i> Male Officers</span>
                            <span>${m} (${pctM}%)</span>
                        </div>
                        <div class="w-full bg-slate-100 rounded-full h-2.5">
                            <div class="bg-blue-500 h-2.5 rounded-full shadow-sm" style="width: ${pctM}%"></div>
                        </div>
                    </div>

                    <div class="space-y-1.5">
                        <div class="flex justify-between text-xs font-semibold">
                            <span class="text-pink-600 flex items-center gap-1"><i class="fa-solid fa-venus"></i> Female Officers</span>
                            <span>${f} (${pctF}%)</span>
                        </div>
                        <div class="w-full bg-slate-100 rounded-full h-2.5">
                            <div class="bg-pink-500 h-2.5 rounded-full shadow-sm" style="width: ${pctF}%"></div>
                        </div>
                    </div>

                    <div class="bg-slate-50 border border-slate-100 p-3 rounded-xl text-[11px] text-slate-500 leading-relaxed">
                        Gender balance is crucial for security checkpoints. A balanced ratio on the roster helps supervisors distribute coverage evenly.
                    </div>
                </div>
            `;
        }

        function renderTransitionTimeline() {
            const cards = document.getElementById("transitionCards");
            cards.innerHTML = "";

            const vacInAirport = rawTransition
                .filter(t => t.From_Department === activeAirport && String(t.Inbound_Outbound).toLowerCase() === 'outbound')
                .sort((a,b) => new Date(a.Transition_Date) - new Date(b.Transition_Date))
                .slice(0, 4);

            if (vacInAirport.length === 0) {
                cards.innerHTML = `
                    <div class="col-span-4 text-center py-6 text-xs text-slate-400">
                        No upcoming departures listed for ${activeAirport}.
                    </div>
                `;
                return;
            }

            vacInAirport.forEach(t => {
                const emp = rawRoster.find(r => r.Title === t.Title) || {};
                cards.innerHTML += `
                    <div class="bg-slate-50 border border-slate-150 rounded-xl p-3.5 space-y-2 hover:shadow-sm transition">
                        <div class="flex justify-between items-start">
                            <span class="text-xs font-bold text-slate-800">${t.Title}</span>
                            <span class="bg-slate-200 text-slate-700 text-[10px] font-bold px-1.5 py-0.5 rounded">${emp.Position || 'TSO'}</span>
                        </div>
                        <div class="text-xs font-bold text-slate-900">${emp.Proper_Name || 'Unknown Employee'}</div>
                        <div class="text-[11px] text-slate-500 flex items-center gap-1">
                            <i class="fa-solid fa-calendar-day text-blue-500"></i> ${t.Transition_Date || 'TBD'}
                        </div>
                        <div class="text-[10px] text-red-600 font-bold bg-red-50 border border-red-100 rounded py-1 px-1.5 text-center mt-1">
                            <i class="fa-solid fa-person-walking-arrow-right"></i> ${t.Reason || 'Leaving'}
                        </div>
                    </div>
                `;
            });
        }
