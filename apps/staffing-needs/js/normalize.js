        // Broad-Spectrum Schema Normalizer to resolve column header casing and spacing mismatches
        function normalizeDataset(dataset, schemaType) {
            if (!dataset || dataset.length === 0) return [];

            return dataset.map(row => {
                const normalized = {};

                // Case and symbol agnostic lookup helper
                function getVal(variants) {
                    for (let variant of variants) {
                        const cleanVariant = variant.toLowerCase().replace(/[\s_-]+/g, '');
                        for (let k in row) {
                            const cleanKey = k.replace(/^\uFEFF/, '').toLowerCase().replace(/[\s_-]+/g, '');
                            if (cleanKey === cleanVariant) {
                                return row[k];
                            }
                        }
                    }
                    return "";
                }

                if (schemaType === 'roster') {
                    normalized.Title = cleanStr(getVal(['Title', 'Employee_Id', 'Employee ID', 'ID', 'EmployeeNo']));
                    normalized.Proper_Name = cleanStr(getVal(['Proper_Name', 'Proper Name', 'Name', 'FullName', 'EmployeeName']));
                    normalized.Sex = cleanStr(getVal(['Sex', 'Gender', 'S'])).toUpperCase();
                    normalized.Airport = cleanStr(getVal(['Airport', 'Airport_Code', 'Airport Code', 'Dept', 'Department'])).toUpperCase();
                    normalized.Position = cleanStr(getVal(['Position', 'Role', 'TitlePosition', 'JobTitle']));
                    // Prioritize Employment_Status (Active/Pending) over Status (FT/PT)
                    normalized.Status = cleanStr(getVal(['Employment_Status', 'EmploymentStatus', 'Status']));
                    normalized.EOD = getVal(['EOD', 'Entry_Date', 'Entry Date', 'EOD_Date']);
                    normalized.SCD = getVal(['SCD', 'SCD_Date', 'SCD Date']);
                    normalized.NDO = getVal(['NDO', 'NDO_Status', 'NDO Status', 'NonDutyOfficer']);
                    normalized.Separation_Date = getVal(['Separation_Date', 'Separation Date', 'SeparationDate']);
                }
                else if (schemaType === 'schedule') {
                    normalized.ID = cleanStr(getVal(['ID', 'Schedule_ID', 'Schedule ID']));
                    normalized.Employee_Id = cleanStr(getVal(['Employee_Id', 'Employee ID', 'Employee_ID', 'Title', 'EmpId']));
                    normalized.Airport_Code = cleanStr(getVal(['Airport_Code', 'Airport Code', 'Airport', 'Location'])).toUpperCase();
                    normalized.Bid_Line = cleanStr(getVal(['Bid_Line', 'Bid Line', 'Line', 'LineNo', 'ShiftLine']));
                    normalized.Position = cleanStr(getVal(['Position', 'Role', 'JobClass']));
                    normalized.Shift_Time = cleanStr(getVal(['Shift_Time', 'Shift Time', 'Hours', 'ShiftHours']));
                    normalized.RDO = cleanStr(getVal(['RDO', 'RDO_Days', 'RDO Days']));

                    // Days of week
                    daysList.forEach(day => {
                        normalized[day] = cleanStr(getVal([day]));
                    });
                }
                else if (schemaType === 'transition') {
                    normalized.Title = cleanStr(getVal(['Title', 'Employee_Id', 'Employee ID', 'ID', 'EmpId']));
                    normalized.Transition_Type = cleanStr(getVal(['Transition_Type', 'Transition Type', 'Type']));
                    normalized.Inbound_Outbound = cleanStr(getVal(['Inbound_Outbound', 'Inbound Outbound', 'Direction']));
                    normalized.Transition_Date = getVal(['Transition_Date', 'Transition Date', 'Date']);
                    normalized.From_Department = cleanStr(getVal(['From_Department', 'From Department', 'FromDept', 'From'])).toUpperCase();
                    normalized.To_Department = cleanStr(getVal(['To_Department', 'To Department', 'ToDept', 'To'])).toUpperCase();
                    normalized.Reason = cleanStr(getVal(['Reason', 'TransitionReason', 'ReasonCode']));
                }
                else if (schemaType === 'promotion') {
                    normalized.Title = cleanStr(getVal(['Title', 'Employee_Id', 'Employee ID', 'ID', 'EmpId']));
                    normalized.Old_Position = cleanStr(getVal(['Old_Position', 'Old Position', 'Current_Position', 'Current Position']));
                    normalized.New_Position = cleanStr(getVal(['New_Position', 'New Position', 'Target_Position', 'Target Position']));
                    normalized.Start_Date = getVal(['Start_Date', 'Start Date', 'PromoDate', 'PromotionDate']);
                }

                return normalized;
            });
        }
