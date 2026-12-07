        // Switch menu tabs (preserves 'relative' class so badges stay pinned inside buttons)
        function switchTab(tabName) {
            currentTab = tabName;
            const btnIds = ["overview", "coverage", "balancer", "vacancies", "exclusions", "dataexplorer"];

            btnIds.forEach(id => {
                const btn = document.getElementById(`tabBtn-${id}`);
                if (id === tabName) {
                    btn.className = "flex items-center gap-3 px-4 py-3 rounded-lg font-semibold w-full text-left transition bg-blue-600 text-white shadow relative";
                } else {
                    btn.className = "flex items-center gap-3 px-4 py-3 rounded-lg font-semibold w-full text-left text-slate-400 hover:text-white hover:bg-slate-800 transition relative";
                }
            });

            btnIds.forEach(id => {
                document.getElementById(`tabContent-${id}`).classList.add("hidden");
            });
            document.getElementById(`tabContent-${tabName}`).classList.remove("hidden");

            if (tabName === "coverage") {
                updateCoverageChart();
            }
        }

        // Switch single-day/weekly sub-views inside Coverage tab
        function setCoverageView(view) {
            coverageTabSubView = view;
            const singleBtn = document.getElementById("coverageBtn-single");
            const weeklyBtn = document.getElementById("coverageBtn-weekly");
            const singleContainer = document.getElementById("singleDayContainer");
            const weeklyContainer = document.getElementById("weeklyMatrixContainer");
            const dayFilter = document.getElementById("dayFilterContainer");

            if (view === "single") {
                singleBtn.className = "pb-3 text-sm font-bold border-b-2 border-blue-600 text-blue-600 transition";
                weeklyBtn.className = "pb-3 text-sm font-semibold text-slate-400 hover:text-slate-800 transition";
                singleContainer.classList.remove("hidden");
                weeklyContainer.classList.add("hidden");
                dayFilter.classList.remove("hidden");
                updateCoverageChart();
            } else {
                weeklyBtn.className = "pb-3 text-sm font-bold border-b-2 border-blue-600 text-blue-600 transition";
                singleBtn.className = "pb-3 text-sm font-semibold text-slate-400 hover:text-slate-800 transition";
                singleContainer.classList.add("hidden");
                weeklyContainer.classList.remove("hidden");
                dayFilter.classList.add("hidden");
                renderWeeklyMatrix();
            }
        }

        // Handle Global Airport Change
        function handleAirportChange() {
            activeAirport = document.getElementById("airportFilter").value;
            resetSandbox();
            rebuildExclusions();
            updateDashboardView();
        }

        // Global redraw
        function updateDashboardView() {
            updateKPIs();
            renderAlerts();
            renderGenderRatio();
            renderTransitionTimeline();
            updateCoverageChart();
            renderSandbox();
            renderVacancies();
            renderExclusionDirectory();
            renderRawExplorer();
        }

        function resetAllData() {
            rawRoster = [];
            rawSchedule = [];
            rawTransition = [];
            rawPromotion = [];
            sandboxAssignments = {};
            excludedEmployeeIds.clear();
            manualInclusions.clear();
            manualExclusions.clear();

            document.getElementById("uploadSection").classList.remove("hidden");
            document.getElementById("dashboardSection").classList.add("hidden");
            document.getElementById("airportSelectorContainer").classList.add("hidden");
            document.getElementById("resetDataBtn").classList.add("hidden");
            resetFileInput();
        }
