        // State variables to hold parsed sheets
        let rawRoster = [];
        let rawSchedule = [];
        let rawTransition = [];
        let rawPromotion = [];

        // Derived datasets
        let activeAirport = "";
        let airportsList = [];
        let currentTab = "overview";
        let coverageTabSubView = "single"; // "single" or "weekly"
        let currentExplorerTable = "roster";
        let coverageChartInstance = null;

        // Promotion assignments sandbox mapping (Employee_Id -> Line / Schedule Object)
        let sandboxAssignments = {};

        // Exclusions tracking
        let excludedEmployeeIds = new Set();
        let manualExclusions = new Set();
        let manualInclusions = new Set();

        // Day translation mappings
        const daysList = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];

        // Helper for safe trimmed string comparison
        function cleanStr(val) {
            if (val === undefined || val === null) return "";
            return String(val).trim();
        }

        function escapeHtml(val) {
            const amp = String.fromCharCode(38);
            return String(val ?? "")
                .replace(new RegExp(amp, "g"), amp + "amp;")
                .replace(/</g, amp + "lt;")
                .replace(/>/g, amp + "gt;")
                .replace(/"/g, amp + "quot;")
                .replace(/'/g, amp + "#39;");
        }

        // Blank employment status is Active. Only an explicit non-active value is inactive.
        function isActiveStatus(status) {
            const value = String(status ?? "").trim().toLowerCase();
            return value === "" || value === "active";
        }

        function isOutboundTransition(row) {
            const dir = String(row && row.Inbound_Outbound || "").trim().toLowerCase();
            return dir === "outbound" || dir === "out";
        }

        // If no row has Inbound_Outbound, the column is missing: keep every departure from the airport.
        function departuresForAirport(airport) {
            const rows = rawTransition.filter(t => t.From_Department === airport);
            const columnPresent = rawTransition.some(t => String(t.Inbound_Outbound || "").trim() !== "");
            if (!columnPresent) return rows;
            return rows.filter(isOutboundTransition);
        }
