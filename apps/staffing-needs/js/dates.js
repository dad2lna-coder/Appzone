        // Excel Serial Date Converter
        function formatExcelDate(serialVal) {
            if (!serialVal) return "";

            if (isNaN(serialVal)) {
                return String(serialVal).trim();
            }

            const num = Number(serialVal);
            if (num > 30000 && num < 60000) {
                const utcDays = Math.floor(num - 25569);
                const date = new Date(utcDays * 86400 * 1000);

                const y = date.getUTCFullYear();
                const m = String(date.getUTCMonth() + 1).padStart(2, '0');
                const d = String(date.getUTCDate()).padStart(2, '0');
                return `${y}-${m}-${d}`;
            }

            return String(serialVal).trim();
        }

        // Normalize dates to resolve numeric Excel anomalies
        function processDateFormats() {
            rawTransition.forEach(row => {
                if (row.Transition_Date) {
                    row.Transition_Date = formatExcelDate(row.Transition_Date);
                }
            });
            rawPromotion.forEach(row => {
                if (row.Start_Date) {
                    row.Start_Date = formatExcelDate(row.Start_Date);
                }
            });
            rawRoster.forEach(row => {
                if (row.EOD) row.EOD = formatExcelDate(row.EOD);
                if (row.SCD) row.SCD = formatExcelDate(row.SCD);
                if (row.SD) row.SD = formatExcelDate(row.SD);
                if (row.Separation_Date) row.Separation_Date = formatExcelDate(row.Separation_Date);
            });
        }
