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
