        function renderVacancies() {
            const tbody = document.getElementById("vacanciesTableBody");
            tbody.innerHTML = "";

            const vacInAirport = rawTransition.filter(t => t.From_Department === activeAirport && String(t.Inbound_Outbound).toLowerCase() === 'outbound');

            if (vacInAirport.length === 0) {
                tbody.innerHTML = `
                    <tr>
                        <td colspan="8" class="p-6 text-center text-xs text-slate-400">No upcoming departures listed for ${activeAirport}.</td>
                    </tr>
                `;
                return;
            }

            vacInAirport.forEach(t => {
                const emp = rawRoster.find(r => r.Title === t.Title) || {};
                const sched = rawSchedule.find(s => s.Employee_Id === t.Title) || {};
                const schedLine = sched.Bid_Line ? `${sched.Bid_Line} (${sched.Shift_Time})` : "Unscheduled / Pool";

                tbody.innerHTML += `
                    <tr class="hover:bg-slate-50 text-xs">
                        <td class="p-3 font-bold text-slate-900">${t.Title}</td>
                        <td class="p-3 font-semibold text-slate-700">${emp.Proper_Name || 'Unknown Employee'}</td>
                        <td class="p-3"><span class="bg-slate-100 text-slate-700 px-2 py-0.5 rounded font-bold">${emp.Position || 'TSO'}</span></td>
                        <td class="p-3">${emp.Sex || '-'}</td>
                        <td class="p-3 font-bold text-slate-800">${t.Transition_Date || 'TBD'}</td>
                        <td class="p-3 text-red-600 font-bold bg-red-50/30">${t.Transition_Type || 'Outbound'}</td>
                        <td class="p-3 text-slate-500 font-medium">${schedLine}</td>
                        <td class="p-3 text-slate-600 text-[11px]">${t.Reason || '-'}</td>
                    </tr>
                `;
            });
        }
