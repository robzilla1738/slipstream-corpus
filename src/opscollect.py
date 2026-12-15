import json
import random
import traceback

from fixture_server import FixtureState, start_server
from util import DATA_ROOT, PROJECT_ROOT, monotonic_ms, sha256_bytes, stable_hash, utc_now, write_bytes_atomic, write_json_atomic
from webcollect import capture_observation, chrome_executable

ASSETS = ["Pump P-101", "Air handler AHU-4", "Generator G-2", "Boiler B-7", "Lift L-12", "Compressor C-3"]
TECHS = ["A. Rivera", "M. Chen", "S. Patel", "J. Okafor", "L. Brooks"]
LOCATIONS = ["Level B1", "Level 1", "Level 2", "Roof", "Yard", "Warehouse"]
SUPERVISORS = ["R. Kim", "D. Alvarez", "P. Morgan", "T. Nguyen"]
ACCOUNTS = ["100-Operations", "210-Capital", "305-Maintenance", "420-Project", "510-Contingency"]
VENDORS = ["Northstar Electric", "Beacon Plumbing", "Summit HVAC", "Ironclad Supply", "Canyon Materials"]
EMPLOYEES = ["E. Brooks", "J. Smith", "N. Garcia", "R. Patel", "S. Wong"]
COST_CODES = ["01-120", "03-310", "05-540", "09-910", "26-020"]


def slug(value):
    return "".join(c.lower() if c.isalnum() else "-" for c in str(value)).strip("-")


def field(key, label, typ, options=None, page=1, input_type=None, optional=False):
    return {"key": key, "label": label, "type": typ, "options": options or [], "page": page, "input_type": input_type, "optional": optional}


SPECS = {
    "maintenance_schedule": {
        "title": "Preventive Maintenance Scheduler", "subtitle": "Create a synthetic recurring asset maintenance window", "submit_label": "Create schedule", "success_label": "Schedule created", "modal_title": "Confirm maintenance schedule",
        "fields": [field("asset", "Asset", "select", ASSETS), field("priority", "Priority", "radio", ["Routine", "Urgent", "Critical"]), field("date", "Start date", "input", input_type="date"), field("recurrence", "Recurrence", "select", ["Weekly", "Monthly", "Quarterly"]), field("technician", "Technician", "select", TECHS), field("notes", "Access notes", "textarea")],
    },
    "safety_incident_report": {
        "title": "Safety Incident Intake", "subtitle": "Report a synthetic jobsite safety observation", "submit_label": "Submit report", "success_label": "Report submitted", "modal_title": "Confirm incident report",
        "fields": [field("severity", "Severity", "radio", ["Observation", "Near miss", "Recordable"]), field("location", "Location", "select", LOCATIONS), field("date", "Incident date", "input", input_type="date"), field("supervisor", "Notify supervisor", "select", SUPERVISORS), field("description", "What happened", "textarea"), field("corrective_action", "Immediate corrective action", "textarea")],
    },
    "budget_transfer": {
        "title": "Budget Transfer Approval", "subtitle": "Move synthetic budget between cost accounts", "submit_label": "Approve transfer", "success_label": "Transfer approved", "modal_title": "Confirm budget transfer",
        "fields": [field("from_account", "From account", "select", ACCOUNTS), field("to_account", "To account", "select", ACCOUNTS), field("amount", "Amount", "input", input_type="number"), field("effective_date", "Effective date", "input", input_type="date"), field("justification", "Justification", "textarea")],
    },
    "purchase_requisition": {
        "title": "Purchase Requisition Wizard", "subtitle": "Request synthetic materials through a multistep approval flow", "submit_label": "Submit requisition", "success_label": "Requisition submitted", "modal_title": "Confirm requisition", "wizard": True, "page_titles": ["Vendor and item", "Quantity and budget", "Timing and justification"],
        "fields": [field("vendor", "Vendor", "select", VENDORS, page=1), field("item", "Item description", "textarea", page=1), field("quantity", "Quantity", "input", page=2, input_type="number"), field("unit_cost", "Estimated unit cost", "input", page=2, input_type="number"), field("account", "Budget account", "select", ACCOUNTS, page=2), field("urgency", "Urgency", "radio", ["Standard", "Expedite", "Emergency"], page=3), field("needed_date", "Needed date", "input", page=3, input_type="date"), field("justification", "Business justification", "textarea", page=3)],
    },
    "inventory_reconciliation": {
        "title": "Inventory Reconciliation", "subtitle": "Correct synthetic stock counts after a physical inventory", "submit_label": "Save reconciliation", "success_label": "Reconciliation saved", "modal_title": "Confirm inventory correction", "table": {"label": "Inventory items", "columns": ["ID", "Item", "Location", "Expected"]},
        "fields": [field("counted_qty", "Counted quantity", "input", input_type="number"), field("variance_reason", "Variance reason", "select", ["Miscount", "Damage", "Transfer not posted", "Unit conversion"]), field("notes", "Reconciliation notes", "textarea")],
    },
    "equipment_checkout": {
        "title": "Equipment Checkout", "subtitle": "Check out synthetic tools and equipment", "submit_label": "Confirm checkout", "success_label": "Checkout recorded", "modal_title": "Confirm equipment checkout", "table": {"label": "Equipment", "columns": ["ID", "Equipment", "Location", "Status"]},
        "fields": [field("borrower", "Borrower", "select", EMPLOYEES), field("checkout_date", "Checkout date", "input", input_type="date"), field("return_date", "Return date", "input", input_type="date"), field("condition", "Condition", "radio", ["Good", "Worn", "Needs inspection"])],
    },
    "access_review": {
        "title": "Access Recertification", "subtitle": "Review synthetic system access assignments", "submit_label": "Record review", "success_label": "Review recorded", "modal_title": "Confirm access review", "table": {"label": "User access", "columns": ["ID", "User", "Role", "Last login"]},
        "fields": [field("access_level", "Recertified access", "select", ["Remove", "Read only", "Editor", "Administrator"]), field("decision", "Decision", "radio", ["Approve", "Modify", "Revoke"]), field("review_date", "Review date", "input", input_type="date"), field("notes", "Review notes", "textarea")],
    },
    "quality_inspection": {
        "title": "Quality Inspection Checklist", "subtitle": "Complete a synthetic installation quality inspection", "submit_label": "Submit inspection", "success_label": "Inspection submitted", "modal_title": "Confirm inspection",
        "fields": [field("area", "Inspection area", "select", LOCATIONS), field("measurements_checked", "Measurements checked", "checkbox"), field("photos_attached", "Photos attached", "checkbox"), field("result", "Result", "radio", ["Pass", "Pass with notes", "Fail"]), field("deficiency_notes", "Deficiency or follow-up notes", "textarea")],
    },
    "contract_renewal": {
        "title": "Contract Renewal Review", "subtitle": "Renew synthetic service agreements", "submit_label": "Approve renewal", "success_label": "Renewal approved", "modal_title": "Confirm contract renewal", "table": {"label": "Contracts", "columns": ["ID", "Vendor", "Expires", "Value"]},
        "fields": [field("term", "Renewal term", "select", ["6 months", "12 months", "24 months"]), field("value", "Renewal value", "input", input_type="number"), field("notice_date", "Notice date", "input", input_type="date"), field("auto_renew", "Allow automatic renewal", "checkbox")],
    },
    "crew_timesheet": {
        "title": "Crew Timesheet Entry", "subtitle": "Enter synthetic crew time for payroll review", "submit_label": "Submit timesheet", "success_label": "Timesheet submitted", "modal_title": "Confirm timesheet",
        "fields": [field("employee", "Employee", "select", EMPLOYEES), field("week_start", "Week start", "input", input_type="date"), field("regular_hours", "Regular hours", "input", input_type="number"), field("overtime_hours", "Overtime hours", "input", input_type="number"), field("cost_code", "Cost code", "select", COST_CODES), field("overtime_reason", "Overtime reason", "textarea")],
    },
}


def spec_entry(title, subtitle, submit_label, fields, instruction_template, text_values, wizard=False, page_titles=None):
    return {"title": title, "subtitle": subtitle, "submit_label": submit_label, "success_label": submit_label + " recorded", "modal_title": "Confirm " + title.lower(), "fields": fields, "instruction_template": instruction_template, "text_values": text_values, "wizard": wizard, "page_titles": page_titles or []}


EXTRA_SPECS = {
    "submittal_review": spec_entry("Submittal Review", "Review a synthetic product submittal", "Record submittal review", [field("submittal_id", "Submittal ID", "input"), field("spec_section", "Specification section", "input"), field("decision", "Review decision", "radio", ["Approved", "Approved as noted", "Revise and resubmit"]), field("reviewer", "Reviewer", "select", TECHS), field("review_date", "Review date", "input", input_type="date"), field("comments", "Review comments", "textarea")], "Review submittal {submittal_id} for specification section {spec_section}. Record decision {decision}, reviewer {reviewer}, review date {review_date}, and comments: {comments}", {"submittal_id": ["SUB-104-A", "SUB-218-C", "SUB-330-B"], "spec_section": ["03 30 00 Cast-in-Place Concrete", "23 05 93 Testing Adjusting Balancing", "26 05 19 Low-Voltage Conductors"], "comments": ["No exceptions taken beyond noted dimensions.", "Resubmit missing installation clearances.", "Coordinate finish color before fabrication."]}),
    "rfi_response": spec_entry("RFI Response", "Answer a synthetic request for information", "Submit RFI response", [field("rfi_number", "RFI number", "input"), field("priority", "Priority", "radio", ["Informational", "Important", "Critical path"]), field("responder", "Responder", "select", SUPERVISORS), field("due_date", "Due date", "input", input_type="date"), field("answer", "Response", "textarea"), field("cost_impact", "Cost impact", "radio", ["None", "Potential", "Confirmed"])], "Submit the response to {rfi_number} with {priority} priority. Responder {responder}, due {due_date}, cost impact {cost_impact}. Response: {answer}", {"rfi_number": ["RFI-041", "RFI-117", "RFI-289"], "answer": ["Use the dimension shown in revised detail A-501.", "Confirm routing with the mechanical coordinator before rough-in.", "The specified finish remains unchanged."]}),
    "change_order_estimate": spec_entry("Change Order Estimate", "Prepare a synthetic multistep change estimate", "Submit estimate", [field("scope", "Scope summary", "textarea", page=1), field("labor_hours", "Labor hours", "input", input_type="number", page=2), field("material_cost", "Material cost", "input", input_type="number", page=2), field("equipment_cost", "Equipment cost", "input", input_type="number", page=2), field("cost_code", "Cost code", "select", COST_CODES, page=2), field("schedule_impact", "Schedule impact", "radio", ["None", "1-3 days", "Over 3 days"], page=3), field("needed_date", "Pricing needed date", "input", input_type="date", page=3), field("assumptions", "Assumptions", "textarea", page=3)], "Prepare a change order estimate for scope: {scope} Use {labor_hours} labor hours, material ${material_cost}, equipment ${equipment_cost}, cost code {cost_code}, schedule impact {schedule_impact}, pricing needed {needed_date}. Assumptions: {assumptions}", {"scope": ["Add isolation valves at level two.", "Relocate the electrical panel feeder.", "Patch and finish the shaft wall opening."], "assumptions": ["Normal working hours and clear access.", "No premium-time labor included.", "Owner furnished equipment arrives before mobilization."]}, wizard=True, page_titles=["Scope", "Cost", "Timing"]),
    "pay_application_review": spec_entry("Pay Application Review", "Review a synthetic progress payment", "Record payment review", [field("application_number", "Application number", "input"), field("period_end", "Period ending", "input", input_type="date"), field("percent_complete", "Percent complete", "input", input_type="number"), field("retainage_verified", "Retainage verified", "checkbox"), field("status", "Review status", "radio", ["Recommend", "Hold", "Reject"]), field("notes", "Review notes", "textarea")], "Review pay application {application_number} ending {period_end}. Enter {percent_complete} percent complete, verify retainage, set status {status}, and notes: {notes}", {"application_number": ["PA-07", "PA-11", "PA-18"], "notes": ["Backup matches field quantities.", "Hold pending certified payroll.", "Retainage calculation matches contract."]}),
    "procurement_expedite": spec_entry("Procurement Expediting", "Expedite a synthetic purchase order", "Record expediting action", [field("po_number", "Purchase order", "input"), field("vendor", "Vendor", "select", VENDORS), field("promised_date", "Promised date", "input", input_type="date"), field("expedite_level", "Expedite level", "radio", ["Monitor", "Call vendor", "Escalate"]), field("freight_upgrade", "Upgrade freight", "checkbox"), field("notes", "Expediting notes", "textarea")], "Expedite purchase order {po_number} from {vendor}, promised {promised_date}. Set level {expedite_level}; choose freight upgrade and notes: {notes}", {"po_number": ["PO-7814", "PO-8820", "PO-9142"], "notes": ["Vendor confirmed fabrication is on schedule.", "Escalate if ship date slips again.", "Freight upgrade required for critical path delivery."]}),
    "material_delivery": spec_entry("Material Delivery Coordination", "Coordinate a synthetic material delivery", "Schedule delivery", [field("material", "Material", "input"), field("quantity", "Quantity", "input", input_type="number"), field("delivery_date", "Delivery date", "input", input_type="date"), field("location", "Delivery location", "select", LOCATIONS), field("lift_required", "Lift required", "checkbox"), field("receiving_notes", "Receiving notes", "textarea")], "Schedule delivery of {quantity} units of {material} to {location} on {delivery_date}. Mark lift required and enter receiving notes: {receiving_notes}", {"material": ["pipe insulation", "door hardware", "air handlers", "precast panels"], "receiving_notes": ["Inspect packaging before acceptance.", "Stage indoors away from active traffic.", "Crane pick must be coordinated one day ahead."]}),
    "equipment_maintenance_log": spec_entry("Equipment Maintenance Log", "Log synthetic equipment service", "Save maintenance log", [field("equipment", "Equipment", "input"), field("service_date", "Service date", "input", input_type="date"), field("hours", "Meter hours", "input", input_type="number"), field("service_type", "Service type", "select", ["Inspection", "Repair", "Calibration", "Cleaning"]), field("returned", "Returned to service", "checkbox"), field("notes", "Service notes", "textarea")], "Log {service_type} for {equipment} on {service_date} at {hours} meter hours. Mark returned to service and notes: {notes}", {"equipment": ["core drill CD-4", "scissor lift SL-2", "generator G-7", "laser level LL-9"], "notes": ["No defects found.", "Replaced worn brushes and tested operation.", "Calibration sticker updated."]}),
    "toolbox_talk": spec_entry("Toolbox Talk Record", "Record a synthetic safety briefing", "Save toolbox talk", [field("topic", "Topic", "input"), field("talk_date", "Talk date", "input", input_type="date"), field("presenter", "Presenter", "select", SUPERVISORS), field("attendee_count", "Attendee count", "input", input_type="number"), field("questions", "Questions raised", "textarea"), field("followup_required", "Follow-up required", "checkbox")], "Record a toolbox talk on {topic} held {talk_date}, presenter {presenter}, {attendee_count} attendees. Mark follow-up required and enter questions: {questions}", {"topic": ["ladder inspection", "silica dust control", "lift shutdown zones", "hot work permits"], "questions": ["Who inspects ladders after rain exposure?", "Where is the silica exposure plan posted?", "Can operators enter the shutdown zone during testing?"]}),
    "hazard_analysis": spec_entry("Job Hazard Analysis", "Prepare a synthetic task hazard analysis", "Save hazard analysis", [field("task_name", "Task", "input"), field("location", "Location", "select", LOCATIONS), field("analysis_date", "Analysis date", "input", input_type="date"), field("risk_level", "Initial risk", "radio", ["Low", "Medium", "High"]), field("controls", "Controls", "textarea"), field("ppe_verified", "PPE verified", "checkbox")], "Prepare a hazard analysis for {task_name} at {location} dated {analysis_date}. Initial risk {risk_level}, verify PPE, controls: {controls}", {"task_name": ["overhead drilling", "hot work in mechanical room", "material hoist operation", "roof edge inspection"], "controls": ["Use face shield, dust extraction and barricades.", "Maintain fire watch and remove combustibles.", "Establish exclusion zone and signal person."]}),
    "permit_closeout": spec_entry("Permit Closeout", "Close a synthetic work permit", "Close permit", [field("permit_number", "Permit number", "input"), field("close_date", "Close date", "input", input_type="date"), field("area_clean", "Area clean", "checkbox"), field("inspection_result", "Inspection result", "radio", ["Pass", "Conditional", "Fail"]), field("inspector", "Inspector", "select", TECHS), field("closeout_notes", "Closeout notes", "textarea")], "Close permit {permit_number} on {close_date}. Confirm area clean, record inspection {inspection_result}, inspector {inspector}, notes: {closeout_notes}", {"permit_number": ["HW-104", "EX-219", "CF-332"], "closeout_notes": ["All equipment removed and area released.", "Conditional closeout pending signage.", "Final inspection accepted without exceptions."]}),
    "punch_assignment": spec_entry("Punch List Assignment", "Assign a synthetic punch-list correction", "Assign correction", [field("item_number", "Punch item", "input"), field("location", "Location", "select", LOCATIONS), field("assignee", "Assignee", "select", EMPLOYEES), field("due_date", "Due date", "input", input_type="date"), field("priority", "Priority", "radio", ["Routine", "High", "Milestone critical"]), field("instructions", "Correction instructions", "textarea")], "Assign punch item {item_number} at {location} to {assignee}, due {due_date}, priority {priority}. Instructions: {instructions}", {"item_number": ["PL-018", "PL-127", "PL-342"], "instructions": ["Replace damaged corner bead and repaint.", "Adjust door closer and verify latch.", "Clean diffuser face and replace missing screw."]}),
    "document_control_upload": spec_entry("Document Control Upload", "Register a synthetic controlled document", "Register document", [field("document_number", "Document number", "input"), field("revision", "Revision", "input"), field("discipline", "Discipline", "select", ["Architectural", "Structural", "Mechanical", "Electrical"]), field("status", "Status", "radio", ["For construction", "For review", "Superseded"]), field("received_date", "Received date", "input", input_type="date"), field("distribution_notes", "Distribution notes", "textarea")], "Register document {document_number} revision {revision}, discipline {discipline}, status {status}, received {received_date}. Distribution notes: {distribution_notes}", {"document_number": ["A-601", "M-242", "E-118"], "revision": ["R1", "R3", "C2"], "distribution_notes": ["Notify field engineering and document control.", "Replace prior revision in the field set.", "Route to coordination leads only."]}),
    "drawing_revision_release": spec_entry("Drawing Revision Release", "Release a synthetic drawing revision", "Release revision", [field("drawing", "Drawing", "input"), field("revision", "Revision", "input"), field("release_date", "Release date", "input", input_type="date"), field("clouded", "Changes clouded", "checkbox"), field("narrative", "Revision narrative", "textarea"), field("distribution", "Distribution", "radio", ["Internal", "Field", "Full project team"])], "Release drawing {drawing} revision {revision} on {release_date}. Confirm changes clouded, set distribution {distribution}, narrative: {narrative}", {"drawing": ["S-301", "A-420", "M-130"], "revision": ["R2", "R5", "ASI-7"], "narrative": ["Revised framing around opening.", "Updated shaft lining and door rating.", "Moved diffusers to avoid sprinkler conflict."]}),
    "commissioning_test": spec_entry("Commissioning Test Record", "Record a synthetic system commissioning test", "Submit test record", [field("system", "System", "input", page=1), field("test_date", "Test date", "input", input_type="date", page=1), field("technician", "Technician", "select", TECHS, page=1), field("result", "Result", "radio", ["Pass", "Pass with exceptions", "Fail"], page=2), field("retest_required", "Retest required", "checkbox", page=2), field("readings", "Measured readings", "textarea", page=2), field("notes", "Commissioning notes", "textarea", page=2)], "Record commissioning test for {system} on {test_date} by {technician}. Result {result}, choose retest required, readings {readings}, notes: {notes}", {"system": ["AHU-4 airflow", "fire smoke damper FSD-12", "domestic hot water loop"], "readings": ["Supply 1480 cfm, return 1320 cfm.", "Damper closes in 4 seconds and reopens fully.", "Loop temperature stable at 121 F."], "notes": ["Trend log archived with test.", "Exception written for damper actuator noise.", "No corrective action required."]}, wizard=True, page_titles=["System", "Results"]),
    "warranty_claim": spec_entry("Warranty Claim", "Submit a synthetic warranty issue", "Submit warranty claim", [field("asset", "Asset", "input"), field("install_date", "Install date", "input", input_type="date"), field("failure_date", "Failure date", "input", input_type="date"), field("vendor", "Vendor", "select", VENDORS), field("severity", "Severity", "radio", ["Minor", "Operational", "Critical"]), field("description", "Failure description", "textarea")], "Submit warranty claim for {asset}, installed {install_date}, failed {failure_date}, vendor {vendor}, severity {severity}. Description: {description}", {"asset": ["pump P-8", "roof exhaust fan REF-3", "door operator DO-2"], "description": ["Bearing noise returned after repair.", "Fan intermittently fails to start.", "Operator stops before fully closing."]}),
    "incident_investigation": spec_entry("Incident Investigation", "Document a synthetic incident investigation", "Save investigation", [field("incident_id", "Incident ID", "input"), field("investigator", "Investigator", "select", SUPERVISORS), field("root_cause", "Root cause", "select", ["Planning", "Training", "Equipment", "Environment"]), field("classification", "Classification", "radio", ["First aid", "Recordable", "Near miss"]), field("corrective_actions", "Corrective actions", "textarea"), field("actions_closed", "Actions closed", "checkbox")], "Investigate incident {incident_id} with investigator {investigator}. Root cause {root_cause}, classification {classification}, mark actions closed, corrective actions: {corrective_actions}", {"incident_id": ["INC-009", "INC-044", "INC-108"], "corrective_actions": ["Retrain crew and add inspection checkpoint.", "Replace defective guard and update procedure.", "Increase lighting and revise access route."]}),
    "workforce_assignment": spec_entry("Workforce Assignment", "Assign synthetic labor resources", "Save assignment", [field("employee", "Employee", "select", EMPLOYEES), field("crew", "Crew", "select", ["Crew A", "Crew B", "Crew C"]), field("start_date", "Start date", "input", input_type="date"), field("duration_days", "Duration days", "input", input_type="number"), field("shift", "Shift", "radio", ["Day", "Swing", "Night"]), field("notes", "Assignment notes", "textarea")], "Assign {employee} to {crew} starting {start_date} for {duration_days} days on {shift} shift. Notes: {notes}", {"notes": ["Verify orientation before first shift.", "Pair with lead for first week.", "Assignment covers weather recovery work."]}),
    "training_compliance": spec_entry("Training Compliance", "Record synthetic training compliance", "Save training record", [field("employee", "Employee", "select", EMPLOYEES), field("course", "Course", "input"), field("completion_date", "Completion date", "input", input_type="date"), field("expires_date", "Expiration date", "input", input_type="date"), field("verification_method", "Verification", "radio", ["Certificate", "Instructor", "Online transcript"]), field("notes", "Compliance notes", "textarea")], "Record {course} for {employee}, completed {completion_date}, expires {expires_date}, verification {verification_method}. Notes: {notes}", {"course": ["OSHA 30", "aerial lift operator", "first aid CPR", "silica awareness"], "notes": ["Certificate stored in training file.", "Instructor roster verified.", "Transcript imported from provider portal."]}),
    "asset_depreciation_review": spec_entry("Asset Depreciation Review", "Review synthetic asset depreciation", "Save depreciation review", [field("asset", "Asset", "input"), field("in_service_date", "In-service date", "input", input_type="date"), field("book_value", "Book value", "input", input_type="number"), field("useful_life_years", "Useful life years", "input", input_type="number"), field("impairment", "Impairment indicated", "checkbox"), field("notes", "Review notes", "textarea")], "Review depreciation for {asset}, in service {in_service_date}, book value ${book_value}, useful life {useful_life_years} years. Mark impairment indicated and notes: {notes}", {"asset": ["generator G-7", "batching plant BP-1", "hoist H-4"], "notes": ["No impairment indicators observed.", "Usage hours exceed original assumption.", "Asset remains fully operational."]}),
    "vendor_prequalification": spec_entry("Vendor Prequalification", "Prequalify a synthetic vendor", "Submit prequalification", [field("vendor", "Vendor", "select", VENDORS, page=1), field("trade", "Trade", "input", page=1), field("contact", "Contact", "input", page=1), field("safety_score", "Safety score", "input", input_type="number", page=2), field("financial_capacity", "Financial capacity", "select", ["Limited", "Adequate", "Strong"], page=2), field("insurance_verified", "Insurance verified", "checkbox", page=2), field("decision", "Decision", "radio", ["Approve", "Conditional", "Decline"], page=3), field("review_date", "Review date", "input", input_type="date", page=3), field("notes", "Prequalification notes", "textarea", page=3)], "Prequalify {vendor} for {trade}, contact {contact}. Safety score {safety_score}, financial capacity {financial_capacity}, verify insurance, decision {decision}, review date {review_date}. Notes: {notes}", {"trade": ["electrical", "plumbing", "structural steel", "fire protection"], "contact": ["ops@example.test", "precon@example.test", "estimating@example.test"], "notes": ["References confirmed for comparable work.", "Conditional approval pending updated EMR letter.", "Financial statements support proposed volume."]}, wizard=True, page_titles=["Vendor", "Qualification", "Decision"]),
}

DOMAIN_SPECS = {
    "clinic_appointment_scheduling": spec_entry("Clinic Appointment Scheduling", "Schedule a synthetic patient-coded clinic visit", "Schedule appointment", [field("case_id", "Case ID", "input"), field("clinic", "Clinic", "select", ["Cardiology", "Orthopedics", "Imaging", "Primary care"]), field("appointment_date", "Appointment date", "input", input_type="date"), field("priority", "Priority", "radio", ["Routine", "Soon", "Urgent"]), field("interpreter_needed", "Interpreter needed", "checkbox"), field("notes", "Scheduling notes", "textarea")], "Schedule {case_id} in {clinic} on {appointment_date} with {priority} priority. Mark interpreter needed and notes: {notes}", {"case_id": ["PT-CASE-410", "PT-CASE-522", "PT-CASE-731"], "notes": ["Use reminder call workflow.", "Wheelchair access requested.", "Coordinate with imaging order already on file."]}),
    "bed_turnover_cleaning": spec_entry("Bed Turnover Cleaning", "Record a synthetic bed-turnover cleaning task", "Complete turnover", [field("bed_unit", "Bed unit", "input"), field("location", "Unit", "select", ["North wing", "South wing", "ICU annex", "Step-down"]), field("completion_date", "Completion date", "input", input_type="date"), field("cleaning_level", "Cleaning level", "radio", ["Standard", "Isolation", "Terminal"]), field("inspection_passed", "Inspection passed", "checkbox"), field("notes", "Turnover notes", "textarea")], "Complete bed turnover for {bed_unit} in {location} on {completion_date}. Level {cleaning_level}, inspection passed, notes: {notes}", {"bed_unit": ["BED-N-214", "BED-S-108", "BED-ICU-07"], "notes": ["Mattress cover intact.", "UV cycle completed after cleaning.", "Charge nurse notified for release."]}),
    "medication_inventory_audit": spec_entry("Medication Inventory Audit", "Audit synthetic non-patient medication stock", "Save inventory audit", [field("medication", "Medication", "input"), field("counted_qty", "Counted quantity", "input", input_type="number"), field("audit_date", "Audit date", "input", input_type="date"), field("variance", "Variance category", "radio", ["None", "Count error", "Expired stock"]), field("reconciled", "Reconciled", "checkbox"), field("notes", "Audit notes", "textarea")], "Audit medication stock {medication}: counted {counted_qty} on {audit_date}, variance {variance}, mark reconciled. Notes: {notes}", {"medication": ["saline flush carton", "ibuprofen unit-dose pack", "epinephrine training kit"], "notes": ["No patient information included.", "Expired carton removed for disposal.", "Scanner count matched physical count after correction."]}),
    "sterilization_cycle_log": spec_entry("Sterilization Cycle Log", "Log a synthetic equipment sterilization cycle", "Save cycle log", [field("equipment", "Equipment tray", "input"), field("cycle_date", "Cycle date", "input", input_type="date"), field("cycle_number", "Cycle number", "input", input_type="number"), field("result", "Indicator result", "radio", ["Pass", "Retest", "Fail"]), field("released", "Released for use", "checkbox"), field("notes", "Cycle notes", "textarea")], "Log sterilization cycle {cycle_number} for {equipment} on {cycle_date}. Result {result}, mark released for use, notes: {notes}", {"equipment": ["orthopedic tray ORT-2", "dental cassette DEN-8", "minor procedure tray MPT-4"], "notes": ["Biological indicator negative.", "Packaging seal intact.", "Retest scheduled before release."]}),
    "clinic_supply_reorder": spec_entry("Clinic Supply Reorder", "Reorder synthetic clinic supplies", "Submit supply order", [field("supply_item", "Supply item", "input"), field("quantity", "Quantity", "input", input_type="number"), field("needed_date", "Needed date", "input", input_type="date"), field("stock_level", "Stock level", "radio", ["Normal", "Low", "Critical"]), field("substitute_allowed", "Substitute allowed", "checkbox"), field("notes", "Order notes", "textarea")], "Submit supply order for {quantity} units of {supply_item}, needed {needed_date}, stock level {stock_level}. Mark substitute allowed and notes: {notes}", {"supply_item": ["nitrile gloves", "exam table paper", "alcohol prep pads"], "notes": ["Use approved vendor catalog.", "Critical shortage in triage room.", "Substitute must match latex-free requirement."]}),
    "staff_credential_verification": spec_entry("Staff Credential Verification", "Verify a synthetic staff credential", "Record verification", [field("employee", "Employee", "select", EMPLOYEES), field("credential", "Credential", "input"), field("expires_date", "Expiration date", "input", input_type="date"), field("verification_method", "Verification method", "radio", ["Primary source", "Certificate", "Registry"]), field("verified", "Verified", "checkbox"), field("notes", "Credential notes", "textarea")], "Verify credential {credential} for {employee}, expires {expires_date}, method {verification_method}. Mark verified and notes: {notes}", {"credential": ["registered nurse license", "radiology technologist certificate", "phlebotomy certificate"], "notes": ["Registry lookup matched employee code.", "Renewal reminder created.", "Document stored in credentialing file."]}),
    "biomedical_equipment_inspection": spec_entry("Biomedical Equipment Inspection", "Inspect synthetic biomedical equipment", "Save inspection", [field("asset", "Equipment asset", "input"), field("inspection_date", "Inspection date", "input", input_type="date"), field("technician", "Technician", "select", TECHS), field("result", "Result", "radio", ["Pass", "Repair required", "Remove from service"]), field("tag_updated", "Inspection tag updated", "checkbox"), field("notes", "Inspection notes", "textarea")], "Inspect biomedical asset {asset} on {inspection_date} by {technician}. Result {result}, tag updated, notes: {notes}", {"asset": ["infusion pump IP-114", "defibrillator DEF-3", "portable monitor MON-21"], "notes": ["Battery self-test passed.", "Case crack photographed for repair.", "Device returned to clean storage."]}),
    "course_room_scheduling": spec_entry("Course Room Scheduling", "Schedule a synthetic course room", "Save room assignment", [field("course", "Course", "input"), field("room", "Room", "select", ["Room 101", "Lab B", "Lecture Hall 2", "Studio 4"]), field("meeting_date", "Meeting date", "input", input_type="date"), field("enrollment", "Enrollment", "input", input_type="number"), field("av_required", "AV required", "checkbox"), field("notes", "Scheduling notes", "textarea")], "Assign {course} to {room} on {meeting_date} for {enrollment} students. Mark AV required and notes: {notes}", {"course": ["CHEM-201", "HIST-110", "CIS-340"], "notes": ["Instructor approved room change.", "Lab benches required.", "Recording camera requested."]}),
    "student_records_correction": spec_entry("Student Records Correction", "Correct a synthetic student-coded record", "Submit correction", [field("case_id", "Student case ID", "input"), field("correction_date", "Correction date", "input", input_type="date"), field("field_name", "Field corrected", "select", ["Enrollment status", "Course grade", "Graduation term"]), field("approval", "Approval", "radio", ["Registrar approved", "Advisor approved", "Committee approved"]), field("audit_logged", "Audit logged", "checkbox"), field("notes", "Correction notes", "textarea")], "Correct {field_name} for {case_id} on {correction_date}; approval {approval}, audit logged. Notes: {notes}", {"case_id": ["STU-CASE-2091", "STU-CASE-3177", "STU-CASE-4410"], "notes": ["No personal directory details included.", "Supporting form scanned to case.", "Advisor confirmation attached."]}),
    "exam_accommodation_scheduling": spec_entry("Exam Accommodation Scheduling", "Schedule synthetic exam accommodations", "Save accommodation", [field("case_id", "Student case ID", "input"), field("exam_date", "Exam date", "input", input_type="date"), field("accommodation", "Accommodation", "select", ["Extended time", "Reduced distraction", "Reader support"]), field("room", "Room", "select", ["Testing center A", "Testing center B", "Quiet lab"]), field("confirmed", "Confirmed", "checkbox"), field("notes", "Accommodation notes", "textarea")], "Schedule {accommodation} for {case_id} on {exam_date} in {room}. Mark confirmed and notes: {notes}", {"case_id": ["STU-CASE-2091", "STU-CASE-3177", "STU-CASE-4410"], "notes": ["Instructor notified through secure workflow.", "Seat count verified.", "Extended-time clock configured."]}),
    "substitute_teacher_assignment": spec_entry("Substitute Teacher Assignment", "Assign a synthetic substitute teacher", "Save assignment", [field("employee", "Substitute", "select", EMPLOYEES), field("course", "Class", "input"), field("assignment_date", "Assignment date", "input", input_type="date"), field("coverage_type", "Coverage", "radio", ["Half day", "Full day", "Multi-day"]), field("lesson_plan_received", "Lesson plan received", "checkbox"), field("notes", "Coverage notes", "textarea")], "Assign {employee} to {course} on {assignment_date}, coverage {coverage_type}. Mark lesson plan received and notes: {notes}", {"course": ["Grade 5 mathematics", "Biology section B", "Civics section A"], "notes": ["Badge pickup required at office.", "Lesson plan in shared folder.", "Split lunch duty with lead teacher."]}),
    "textbook_inventory_reconciliation": spec_entry("Textbook Inventory Reconciliation", "Reconcile synthetic textbook inventory", "Save reconciliation", [field("textbook", "Textbook", "input"), field("counted_qty", "Counted quantity", "input", input_type="number"), field("audit_date", "Audit date", "input", input_type="date"), field("variance_reason", "Variance reason", "radio", ["Lost books", "Miscount", "Unreturned loans"]), field("reconciled", "Reconciled", "checkbox"), field("notes", "Inventory notes", "textarea")], "Reconcile {textbook} inventory to {counted_qty} on {audit_date}; variance {variance_reason}, mark reconciled. Notes: {notes}", {"textbook": ["Algebra I class set", "Biology lab manual", "World history edition 4"], "notes": ["Teacher sign-out sheet reviewed.", "Damaged copies separated.", "Replacement order estimate attached."]}),
    "inbound_shipment_receiving": spec_entry("Inbound Shipment Receiving", "Receive a synthetic inbound shipment", "Complete receiving", [field("shipment_id", "Shipment ID", "input"), field("carrier", "Carrier", "select", ["Apex Freight", "BlueRail", "Canyon Logistics"]), field("received_date", "Received date", "input", input_type="date"), field("carton_count", "Carton count", "input", input_type="number"), field("damage_found", "Damage documented", "checkbox"), field("notes", "Receiving notes", "textarea")], "Receive shipment {shipment_id} from {carrier} on {received_date}, {carton_count} cartons. Mark damage documented and notes: {notes}", {"shipment_id": ["SHP-8841", "SHP-9027", "SHP-9133"], "notes": ["Seal number matched bill.", "Two cartons photographed before opening.", "Dock receipt uploaded."]}),
    "carrier_exception_resolution": spec_entry("Carrier Exception Resolution", "Resolve a synthetic carrier exception", "Resolve exception", [field("shipment_id", "Shipment ID", "input"), field("exception_type", "Exception", "select", ["Late pickup", "Missed scan", "Address correction"]), field("resolution_date", "Resolution date", "input", input_type="date"), field("action", "Action", "radio", ["Rebook", "Expedite", "Cancel"]), field("customer_notified", "Customer notified", "checkbox"), field("notes", "Resolution notes", "textarea")], "Resolve {exception_type} on shipment {shipment_id}; action {action}, resolution date {resolution_date}, customer notified. Notes: {notes}", {"shipment_id": ["SHP-8841", "SHP-9027", "SHP-9133"], "notes": ["New ETA sent through tracking workflow.", "Pickup rebooked for morning window.", "Address verified with recipient."]}),
    "warehouse_bin_transfer": spec_entry("Warehouse Bin Transfer", "Transfer synthetic stock between bins", "Save transfer", [field("inventory_item", "Inventory item", "input"), field("quantity", "Quantity", "input", input_type="number"), field("transfer_date", "Transfer date", "input", input_type="date"), field("to_bin", "Destination bin", "select", ["A-01", "B-14", "C-22", "Overflow-3"]), field("scan_verified", "Scan verified", "checkbox"), field("notes", "Transfer notes", "textarea")], "Transfer {quantity} units of {inventory_item} to bin {to_bin} on {transfer_date}. Mark scan verified and notes: {notes}", {"inventory_item": ["filter kit FK-9", "shipping carton SC-24", "replacement belt RB-7"], "notes": ["Bin capacity checked first.", "Transfer performed with scanner workflow.", "Overflow location cleaned before putaway."]}),
    "freight_claim_filing": spec_entry("Freight Claim Filing", "File a synthetic freight claim", "Submit claim", [field("claim_id", "Claim ID", "input"), field("shipment_id", "Shipment ID", "input"), field("claim_amount", "Claim amount", "input", input_type="number"), field("claim_date", "Claim date", "input", input_type="date"), field("claim_type", "Claim type", "radio", ["Damage", "Shortage", "Loss"]), field("photos_attached", "Photos attached", "checkbox"), field("notes", "Claim notes", "textarea")], "Submit freight claim {claim_id} for shipment {shipment_id}, amount ${claim_amount}, type {claim_type}, filed {claim_date}. Photos attached, notes: {notes}", {"claim_id": ["CLM-118", "CLM-230", "CLM-407"], "shipment_id": ["SHP-8841", "SHP-9027", "SHP-9133"], "notes": ["Receiver signed with damage exception.", "Invoice value verified.", "Carrier reference added."]}),
    "forklift_inspection": spec_entry("Forklift Inspection", "Complete a synthetic forklift inspection", "Submit inspection", [field("equipment", "Forklift", "input"), field("inspection_date", "Inspection date", "input", input_type="date"), field("operator", "Operator", "select", EMPLOYEES), field("result", "Result", "radio", ["Pass", "Pass with notes", "Remove from service"]), field("hour_meter", "Hour meter", "input", input_type="number"), field("notes", "Inspection notes", "textarea")], "Inspect forklift {equipment} on {inspection_date}, operator {operator}, hour meter {hour_meter}. Result {result}. Notes: {notes}", {"equipment": ["FL-102", "FL-117", "FL-208"], "notes": ["Fork wear within limit.", "Horn and backup alarm tested.", "Hydraulic leak tagged for service."]}),
    "it_incident_triage": spec_entry("IT Incident Triage", "Triage a synthetic IT incident", "Save triage", [field("incident_id", "Incident ID", "input"), field("service", "Service", "select", ["Email", "VPN", "File share", "Identity"]), field("triage_date", "Triage date", "input", input_type="date"), field("priority", "Priority", "radio", ["P4", "P3", "P2"]), field("assigned_group", "Assigned group", "select", ["Service desk", "Network operations", "Infrastructure"]), field("notes", "Triage notes", "textarea")], "Triage incident {incident_id} for {service} on {triage_date}. Priority {priority}, assign {assigned_group}. Notes: {notes}", {"incident_id": ["INC-10492", "INC-10518", "INC-10602"], "notes": ["Impact limited to one synthetic office.", "User count estimated from monitoring.", "Vendor case not required."]}),
    "change_freeze_exception": spec_entry("Change Freeze Exception", "Request a synthetic change-freeze exception", "Submit exception", [field("change_id", "Change ID", "input"), field("system", "System", "input"), field("needed_date", "Implementation date", "input", input_type="date"), field("risk", "Risk", "radio", ["Low", "Medium", "High"]), field("rollback_plan", "Rollback documented", "checkbox"), field("notes", "Exception justification", "textarea")], "Request freeze exception for change {change_id} on {system}, implementation {needed_date}, risk {risk}. Mark rollback documented. Justification: {notes}", {"change_id": ["CHG-3021", "CHG-3188", "CHG-3304"], "system": ["identity platform", "warehouse API", "finance reporting cluster"], "notes": ["Security patch cannot wait for freeze end.", "Rollback snapshot verified.", "Business owner approved exception window."]}),
    "access_request_provisioning": spec_entry("Access Request Provisioning", "Provision a synthetic access request", "Complete provisioning", [field("request_id", "Request ID", "input"), field("system", "System", "select", ["Warehouse portal", "Finance reporting", "Document repository"]), field("requested_for", "Requested for", "select", EMPLOYEES), field("role", "Role", "radio", ["Viewer", "Editor", "Approver"]), field("manager_approved", "Manager approved", "checkbox"), field("notes", "Provisioning notes", "textarea")], "Provision request {request_id} for {requested_for} in {system}, role {role}. Mark manager approved and notes: {notes}", {"request_id": ["AR-7710", "AR-7814", "AR-7902"], "notes": ["Least-privilege role selected.", "Access expires at project end.", "Ticket audit trail complete."]}),
    "patch_window_scheduling": spec_entry("Patch Window Scheduling", "Schedule a synthetic server patch window", "Schedule window", [field("system", "System", "input"), field("patch_date", "Patch date", "input", input_type="date"), field("duration_minutes", "Duration minutes", "input", input_type="number"), field("impact", "Impact", "radio", ["No outage", "Degraded", "Outage"]), field("backout_plan", "Backout plan attached", "checkbox"), field("notes", "Window notes", "textarea")], "Schedule patch window for {system} on {patch_date}, {duration_minutes} minutes, impact {impact}. Mark backout plan attached. Notes: {notes}", {"system": ["warehouse API cluster", "reporting database", "identity test environment"], "notes": ["Monitoring silence requested.", "Rollback snapshot verified.", "Stakeholder notice sent."]}),
    "backup_failure_remediation": spec_entry("Backup Failure Remediation", "Remediate a synthetic backup failure", "Save remediation", [field("job_id", "Backup job ID", "input"), field("failure_date", "Failure date", "input", input_type="date"), field("failure_type", "Failure type", "select", ["Disk full", "Network timeout", "Agent offline"]), field("action", "Remediation action", "radio", ["Retry", "Reconfigure", "Escalate"]), field("verified", "Rerun verified", "checkbox"), field("notes", "Remediation notes", "textarea")], "Remediate backup job {job_id}, failure {failure_type} on {failure_date}; action {action}, mark rerun verified. Notes: {notes}", {"job_id": ["BK-ORD-221", "BK-SQL-118", "BK-FILE-440"], "notes": ["Rerun completed within window.", "Agent service restarted.", "Capacity alert opened."]}),
    "certificate_renewal": spec_entry("Certificate Renewal", "Renew a synthetic TLS certificate", "Record renewal", [field("certificate_id", "Certificate ID", "input"), field("service", "Service", "input"), field("renewal_date", "Renewal date", "input", input_type="date"), field("expires_date", "New expiration", "input", input_type="date"), field("deployed", "Deployed", "checkbox"), field("notes", "Renewal notes", "textarea")], "Renew certificate {certificate_id} for {service}; renewed {renewal_date}, new expiration {expires_date}, mark deployed. Notes: {notes}", {"certificate_id": ["CERT-2081", "CERT-2117", "CERT-2309"], "service": ["internal portal", "warehouse API", "document service"], "notes": ["Chain validated after deployment.", "Old certificate revoked.", "Monitoring probe recovered."]}),
    "invoice_dispute_resolution": spec_entry("Invoice Dispute Resolution", "Resolve a synthetic invoice dispute", "Resolve dispute", [field("invoice_id", "Invoice ID", "input"), field("vendor", "Vendor", "select", VENDORS), field("dispute_amount", "Disputed amount", "input", input_type="number"), field("resolution_date", "Resolution date", "input", input_type="date"), field("resolution", "Resolution", "radio", ["Pay as billed", "Credit memo", "Partial payment"]), field("notes", "Resolution notes", "textarea")], "Resolve invoice dispute {invoice_id} for {vendor}, disputed ${dispute_amount}, resolution {resolution} on {resolution_date}. Notes: {notes}", {"invoice_id": ["INV-88410", "INV-88452", "INV-88931"], "notes": ["Receiving mismatch corrected.", "Credit memo expected next cycle.", "Partial amount approved after validation."]}),
    "expense_policy_exception": spec_entry("Expense Policy Exception", "Review a synthetic expense exception", "Record decision", [field("case_id", "Expense case ID", "input"), field("employee", "Employee", "select", EMPLOYEES), field("review_date", "Review date", "input", input_type="date"), field("amount", "Exception amount", "input", input_type="number"), field("decision", "Decision", "radio", ["Approve", "Approve once", "Decline"]), field("notes", "Decision notes", "textarea")], "Review expense exception {case_id} for {employee}, amount ${amount}, decision {decision} on {review_date}. Notes: {notes}", {"case_id": ["EXP-1029", "EXP-1184", "EXP-1277"], "notes": ["Receipt documentation complete.", "One-time approval due to travel disruption.", "Policy guidance attached."]}),
    "budget_variance_commentary": spec_entry("Budget Variance Commentary", "Enter synthetic budget variance commentary", "Save commentary", [field("account", "Account", "select", ACCOUNTS), field("period_end", "Period ending", "input", input_type="date"), field("variance_amount", "Variance amount", "input", input_type="number"), field("direction", "Direction", "radio", ["Favorable", "Unfavorable"]), field("reviewed", "Controller reviewed", "checkbox"), field("notes", "Variance explanation", "textarea")], "Enter variance commentary for {account}, period ending {period_end}, variance ${variance_amount} {direction}. Mark controller reviewed. Explanation: {notes}", {"notes": ["Timing difference reverses next period.", "Unplanned rental extension drove variance.", "Savings from delayed staffing are permanent."]}),
    "fixed_asset_transfer": spec_entry("Fixed Asset Transfer", "Transfer a synthetic fixed asset", "Record transfer", [field("asset", "Asset", "input"), field("transfer_date", "Transfer date", "input", input_type="date"), field("from_account", "From cost center", "select", ACCOUNTS), field("to_account", "To cost center", "select", ACCOUNTS), field("custodian_verified", "Custodian verified", "checkbox"), field("notes", "Transfer notes", "textarea")], "Transfer asset {asset} from {from_account} to {to_account} on {transfer_date}. Mark custodian verified and notes: {notes}", {"asset": ["forklift FL-102", "generator G-7", "laser scanner LS-2"], "notes": ["Physical location updated.", "New custodian acknowledged receipt.", "Depreciation transfer approved."]}),
    "month_end_accrual_entry": spec_entry("Month-End Accrual Entry", "Enter a synthetic month-end accrual", "Submit accrual", [field("account", "Account", "select", ACCOUNTS), field("period_end", "Period ending", "input", input_type="date"), field("amount", "Accrual amount", "input", input_type="number"), field("reversal", "Reversal", "radio", ["Auto reverse", "Manual reverse", "No reversal"]), field("support_attached", "Support attached", "checkbox"), field("notes", "Accrual rationale", "textarea")], "Submit accrual for {account}, period ending {period_end}, amount ${amount}, reversal {reversal}. Mark support attached. Rationale: {notes}", {"notes": ["Service received before invoice cutoff.", "Estimate based on signed work order.", "Accrual reverses after invoice posting."]}),
    "lease_renewal_offer": spec_entry("Lease Renewal Offer", "Prepare a synthetic lease renewal offer", "Submit offer", [field("unit", "Unit", "input"), field("offer_date", "Offer date", "input", input_type="date"), field("term_months", "Term months", "input", input_type="number"), field("monthly_rent", "Monthly rent", "input", input_type="number"), field("concession", "Concession", "radio", ["None", "One week", "One month"]), field("notes", "Offer notes", "textarea")], "Prepare renewal offer for unit {unit}: {term_months} months at ${monthly_rent} monthly, concession {concession}, offer date {offer_date}. Notes: {notes}", {"unit": ["Unit 204", "Unit 311", "Unit B-18"], "notes": ["Comparable rent analysis attached.", "Offer expires in ten business days.", "Tenant requested appliance upgrade."]}),
    "tenant_maintenance_triage": spec_entry("Tenant Maintenance Triage", "Triage a synthetic tenant maintenance request", "Save triage", [field("request_id", "Request ID", "input"), field("unit", "Unit", "input"), field("received_date", "Received date", "input", input_type="date"), field("category", "Category", "select", ["Plumbing", "HVAC", "Electrical", "Appliance"]), field("priority", "Priority", "radio", ["Routine", "Urgent", "Emergency"]), field("notes", "Triage notes", "textarea")], "Triage maintenance request {request_id} for unit {unit}, received {received_date}, category {category}, priority {priority}. Notes: {notes}", {"request_id": ["TM-4402", "TM-4471", "TM-4520"], "unit": ["Unit 204", "Unit 311", "Unit B-18"], "notes": ["Tenant availability window recorded.", "No active leak during triage call.", "Vendor access approved."]}),
    "property_inspection_followup": spec_entry("Property Inspection Follow-Up", "Assign synthetic inspection follow-up work", "Assign follow-up", [field("inspection_id", "Inspection ID", "input"), field("unit", "Unit", "input"), field("due_date", "Due date", "input", input_type="date"), field("finding", "Finding", "select", ["Smoke alarm", "HVAC filter", "Exterior damage"]), field("vendor_assigned", "Vendor assigned", "select", VENDORS), field("notes", "Follow-up notes", "textarea")], "Assign follow-up for inspection {inspection_id}, unit {unit}, finding {finding}, vendor {vendor_assigned}, due {due_date}. Notes: {notes}", {"inspection_id": ["PI-902", "PI-915", "PI-944"], "unit": ["Unit 204", "Unit 311", "Unit B-18"], "notes": ["Photo evidence attached.", "Resident notice required.", "Reinspect after vendor completion."]}),
    "key_fob_deactivation": spec_entry("Key Fob Deactivation", "Deactivate a synthetic key fob", "Complete deactivation", [field("fob_id", "Fob ID", "input"), field("unit", "Unit", "input"), field("deactivation_date", "Deactivation date", "input", input_type="date"), field("reason", "Reason", "radio", ["Move out", "Lost", "Damaged"]), field("audit_logged", "Audit logged", "checkbox"), field("notes", "Deactivation notes", "textarea")], "Deactivate fob {fob_id} for unit {unit} on {deactivation_date}, reason {reason}. Mark audit logged and notes: {notes}", {"fob_id": ["FOB-1182", "FOB-1290", "FOB-1317"], "unit": ["Unit 204", "Unit 311", "Unit B-18"], "notes": ["Replacement fee assessed.", "Move-out checklist matched.", "No personal tenant data included."]}),
    "make_ready_scope_approval": spec_entry("Make-Ready Scope Approval", "Approve a synthetic unit make-ready scope", "Approve scope", [field("unit", "Unit", "input"), field("approval_date", "Approval date", "input", input_type="date"), field("budget", "Budget", "input", input_type="number"), field("scope", "Scope level", "radio", ["Refresh", "Standard", "Full turn"]), field("vendor", "Vendor", "select", VENDORS), field("notes", "Scope notes", "textarea")], "Approve make-ready scope for unit {unit}, budget ${budget}, scope {scope}, vendor {vendor}, approval date {approval_date}. Notes: {notes}", {"unit": ["Unit 204", "Unit 311", "Unit B-18"], "notes": ["Paint and flooring included.", "Appliance replacement excluded.", "Target completion before leasing deadline."]}),
}
SPECS.update(EXTRA_SPECS)
SPECS.update(DOMAIN_SPECS)


def generic_ops_values(workflow, seed, rng, date, later):
    spec = SPECS[workflow]
    values = {}
    text_values = spec.get("text_values") or {}
    for f in spec["fields"]:
        key = f["key"]
        if f["type"] in ("select", "radio"):
            opts = f["options"]
            values[key] = opts[(seed + len(key)) % len(opts)]
        elif f["type"] == "checkbox":
            values[key] = True
        elif f.get("input_type") == "date":
            values[key] = later if any(part in key for part in ("due", "needed", "expires", "return")) else date
        elif f.get("input_type") == "number":
            base = {"labor_hours": 18, "material_cost": 1200, "equipment_cost": 450, "percent_complete": 42, "quantity": 12, "hours": 180, "attendee_count": 9, "duration_days": 5, "safety_score": 87, "book_value": 18000, "useful_life_years": 7, "carton_count": 24, "cycle_number": 118, "enrollment": 26, "counted_qty": 34, "claim_amount": 1450, "hour_meter": 1260, "duration_minutes": 45, "dispute_amount": 780, "amount": 1250, "exception_amount": 240, "variance_amount": 4200, "budget": 8600, "monthly_rent": 1480, "term_months": 12}.get(key)
            if base is None:
                base = 800 if any(part in key for part in ("amount", "cost", "budget", "rent", "value")) else 20
            values[key] = str(base + (seed * (len(key) + 3)) % max(10, base // 2))
        else:
            choices = text_values.get(key) or [key.replace("_", " ") + " record"]
            value = choices[(seed + len(key)) % len(choices)]
            if key.endswith(("_id", "_number")) or key in {"drawing", "document_number", "application_number", "po_number"}:
                value = f"{value}-{seed % 100000:05d}"
            values[key] = value
    return values


def make_rows(kind, seed):
    rng = random.Random(seed + 991)
    rows = []
    if kind == "inventory_reconciliation":
        items = ["copper fittings", "anchor bolts", "filter media", "junction boxes", "sealant tubes", "valve kits"]
        for i in range(14):
            rows.append({"id": f"IT-{100 + ((seed + i * 17) % 850)}", "Item": items[(seed + i) % len(items)], "Location": LOCATIONS[(seed + i) % len(LOCATIONS)], "Expected": str(20 + (seed * 3 + i * 11) % 180)})
    elif kind == "equipment_checkout":
        items = ["rotary laser", "torque wrench", "ladder", "core drill", "inspection camera", "tile saw"]
        for i in range(12):
            rows.append({"id": f"EQ-{200 + ((seed + i * 19) % 760)}", "Equipment": items[(seed + i) % len(items)], "Location": LOCATIONS[(seed + i) % len(LOCATIONS)], "Status": "Available" if i % 4 else "Reserved"})
    elif kind == "access_review":
        for i in range(12):
            rows.append({"id": f"USR-{300 + ((seed + i * 13) % 650)}", "User": EMPLOYEES[(seed + i) % len(EMPLOYEES)], "Role": ["Viewer", "Editor", "Approver", "Administrator"][(seed + i) % 4], "Last login": f"2026-{1 + (seed+i)%12:02d}-{1+(seed*2+i)%28:02d}"})
    elif kind == "contract_renewal":
        for i in range(10):
            rows.append({"id": f"CT-{400 + ((seed + i * 23) % 550)}", "Vendor": VENDORS[(seed + i) % len(VENDORS)], "Expires": f"2026-{1 + (seed+i)%12:02d}-{1+(seed*5+i)%28:02d}", "Value": f"${12000+(seed*7+i*3900)%88000:,}"})
    return rows


def generate_ops_task(workflow, seed, episode_id=None):
    rng = random.Random(seed + len(workflow))
    spec = json.loads(json.dumps(SPECS[workflow]))
    spec["key"] = workflow
    episode_id = episode_id or f"webops-{workflow.replace('_','')}-{seed:08x}"
    date = f"2026-{1 + seed % 12:02d}-{1 + (seed * 7) % 28:02d}"
    later = f"2026-{1 + (seed + 2) % 12:02d}-{1 + (seed * 5 + 4) % 28:02d}"
    rows = make_rows(workflow, seed)
    row = rows[(seed * 7) % len(rows)] if rows else None
    v = {}
    if workflow == "maintenance_schedule":
        v = {"asset": ASSETS[(seed+1)%len(ASSETS)], "priority": ["Routine", "Urgent", "Critical"][(seed//3)%3], "date": date, "recurrence": ["Weekly", "Monthly", "Quarterly"][(seed//5)%3], "technician": TECHS[(seed+2)%len(TECHS)], "notes": rng.choice(["Coordinate roof access with security.", "Shut down only after production approval.", "Use lockout tagout before inspection."])}
        instruction = f"Create a {v['recurrence'].lower()} maintenance window for {v['asset']} on {v['date']}. Assign {v['technician']}, set {v['priority'].lower()} priority, and include the access note: {v['notes']}"
    elif workflow == "safety_incident_report":
        v = {"severity": ["Observation", "Near miss", "Recordable"][(seed//4)%3], "location": LOCATIONS[(seed+2)%len(LOCATIONS)], "date": date, "supervisor": SUPERVISORS[(seed+1)%len(SUPERVISORS)], "description": rng.choice(["A cord created a trip hazard near the lift lobby.", "A panel edge was left unguarded during installation.", "Dust control was missing around a cutting station."]), "corrective_action": rng.choice(["Barricaded the area and notified the crew lead.", "Rerouted the cord and added a cover ramp.", "Stopped work until a guard was installed."])}
        instruction = f"Submit a {v['severity'].lower()} safety incident for {v['location']} dated {v['date']}. Notify {v['supervisor']}, describe it as: {v['description']} Corrective action: {v['corrective_action']}"
    elif workflow == "budget_transfer":
        from_account = ACCOUNTS[(seed+1)%len(ACCOUNTS)]; to_account = ACCOUNTS[(seed+3)%len(ACCOUNTS)]
        if to_account == from_account: to_account = ACCOUNTS[(seed+4)%len(ACCOUNTS)]
        v = {"from_account": from_account, "to_account": to_account, "amount": str(500+(seed*37)%45000), "effective_date": date, "justification": rng.choice(["Cover approved scope transfer.", "Align budget with revised procurement plan.", "Move unused contingency to active work package."])}
        instruction = f"Approve a budget transfer of ${v['amount']} from {from_account} to {to_account}, effective {date}. Justification: {v['justification']}"
    elif workflow == "purchase_requisition":
        v = {"vendor": VENDORS[(seed+2)%len(VENDORS)], "item": rng.choice(["fire-rated access panels", "copper pipe insulation", "LED fixture retrofit kits", "high-efficiency filters"]), "quantity": str(2+(seed*3)%80), "unit_cost": str(25+(seed*11)%900), "account": ACCOUNTS[(seed+4)%len(ACCOUNTS)], "urgency": ["Standard", "Expedite", "Emergency"][(seed//5)%3], "needed_date": date, "justification": rng.choice(["Required for approved phase two work.", "Replenishes critical attic stock.", "Supports the owner-directed acceleration."])}
        instruction = f"Submit a requisition to {v['vendor']} for {v['quantity']} units of {v['item']} at ${v['unit_cost']} each. Charge {v['account']}, mark {v['urgency'].lower()}, needed by {date}. Justification: {v['justification']}"
    elif workflow == "inventory_reconciliation":
        v = {"counted_qty": str(5+(seed*7)%150), "variance_reason": ["Miscount", "Damage", "Transfer not posted", "Unit conversion"][(seed//3)%4], "notes": rng.choice(["Physical count verified by two people.", "Damaged units segregated for review.", "Transfer ticket located after cutoff."])}
        instruction = f"Reconcile inventory item {row['id']} ({row['Item']}) to counted quantity {v['counted_qty']} with reason {v['variance_reason']}. Notes: {v['notes']}"
    elif workflow == "equipment_checkout":
        v = {"borrower": EMPLOYEES[(seed+2)%len(EMPLOYEES)], "checkout_date": date, "return_date": later, "condition": ["Good", "Worn", "Needs inspection"][(seed//4)%3]}
        instruction = f"Check out equipment {row['id']} ({row['Equipment']}) to {v['borrower']} from {date} to {later}; record condition {v['condition'].lower()}."
    elif workflow == "access_review":
        v = {"access_level": ["Remove", "Read only", "Editor", "Administrator"][(seed+1)%4], "decision": ["Approve", "Modify", "Revoke"][(seed//3)%3], "review_date": date, "notes": rng.choice(["Access matches current project assignment.", "Reduced privileges after role change.", "No longer requires project system access."])}
        instruction = f"Recertify user access row {row['id']} for {row['User']}: decision {v['decision'].lower()}, access {v['access_level'].lower()}, review date {date}. Notes: {v['notes']}"
    elif workflow == "quality_inspection":
        v = {"area": LOCATIONS[(seed+3)%len(LOCATIONS)], "measurements_checked": True, "photos_attached": True, "result": ["Pass", "Pass with notes", "Fail"][(seed//5)%3], "deficiency_notes": rng.choice(["No open deficiencies observed.", "Sealant touch-up required at two joints.", "Fastener spacing requires correction."])}
        instruction = f"Submit a quality inspection for {v['area']}; check measurements and photos, record result {v['result'].lower()}, with notes: {v['deficiency_notes']}"
    elif workflow == "contract_renewal":
        v = {"term": ["6 months", "12 months", "24 months"][(seed//4)%3], "value": str(8000+(seed*29)%92000), "notice_date": date, "auto_renew": True}
        instruction = f"Approve renewal of contract {row['id']} with {row['Vendor']} for {v['term']} at ${v['value']}; notice date {date}, and enable automatic renewal."
    elif workflow == "crew_timesheet":
        v = {"employee": EMPLOYEES[(seed+1)%len(EMPLOYEES)], "week_start": date, "regular_hours": str(32+(seed*3)%10), "overtime_hours": str(1+(seed*2)%9), "cost_code": COST_CODES[(seed+2)%len(COST_CODES)], "overtime_reason": rng.choice(["Weather recovery schedule", "Owner-requested acceleration", "Critical path coordination"])}
        instruction = f"Submit timesheet for {v['employee']} starting {date}: {v['regular_hours']} regular hours, {v['overtime_hours']} overtime hours, cost code {v['cost_code']}. Overtime reason: {v['overtime_reason']}"
    elif workflow in EXTRA_SPECS or workflow in DOMAIN_SPECS:
        v = generic_ops_values(workflow, seed, rng, date, later)
        instruction = spec.get("instruction_template", "").format(**v)
    else:
        raise ValueError(workflow)
    spec_public = dict(spec)
    return {"schema_version": "task.web_ops.v1", "episode_id": episode_id, "seed": seed, "workflow": workflow, "family": "controlled_web_" + workflow, "primary_origin": "controlled_web", "instruction": instruction, "spec_public": spec_public, "rows": rows, "target_row": row, "values": v, "leakage_group": f"webops-{workflow}-seedgroup-{seed % 29}", "split_group": f"webops-{workflow}-seed-{seed % 29}"}


def control_for_field(f, value=None):
    if f["type"] == "radio":
        return f["key"] + "-" + slug(value)
    return f["key"]


def planned_ops_actions(task):
    actions = []
    if task.get("target_row"):
        actions.append({"op": "click", "control": "row-" + task["target_row"]["id"]})
    spec = task["spec_public"]
    pages = sorted({f.get("page", 1) for f in spec["fields"]})
    for page_no in pages:
        for f in [x for x in spec["fields"] if x.get("page", 1) == page_no]:
            value = task["values"][f["key"]]
            control = control_for_field(f, value)
            if f["type"] == "select":
                actions.append({"op": "select", "control": control, "field": f["key"], "value": value})
            elif f["type"] in ("input", "textarea"):
                actions.append({"op": "type", "control": control, "field": f["key"], "text": str(value)})
            elif f["type"] in ("radio", "checkbox"):
                actions.append({"op": "click", "control": control, "field": f["key"], "value": value})
        if task["spec_public"].get("wizard") and page_no != pages[-1]:
            actions.append({"op": "click", "control": f"next-page-{page_no}", "next_page": page_no + 1})
    actions.extend([{"op": "click", "control": "submit-button"}, {"op": "click", "control": "confirm-button"}, {"op": "report_result", "result": "submitted"}])
    return actions


def ops_state(page, spec):
    keys = [f["key"] for f in spec["fields"]]
    return page.evaluate(
        """(keys) => {
            const out={values:{},selected:(document.querySelector('tbody tr.selected')||{}).dataset?document.querySelector('tbody tr.selected').dataset.id:'',modal:getComputedStyle(document.getElementById('modalback')).display!=='none',message:document.getElementById('message').textContent,active_page:(document.querySelector('.wizard-page.active')||{}).id||''};
            for(const key of keys){
              const radio=document.querySelector(`input[name="${key}"]:checked`);
              const el=document.getElementById(key);
              out.values[key]=radio?radio.value:(el?(el.type==='checkbox'?el.checked:el.value):'');
            }
            return out
        }""",
        keys,
    )


def ops_verify(task, action, after, submission=None):
    expected = observed = None; ok = False
    if action.get("control", "").startswith("row-"):
        expected = {"row_id": task["target_row"]["id"]}; observed = {"row_id": after.get("selected")}; ok = observed == expected
    elif action.get("field"):
        key = action["field"]; expected = {key: task["values"][key]}; observed = {key: (after.get("values") or {}).get(key)}; ok = observed == expected
    elif action.get("next_page"):
        expected = {"active_page": "page-" + str(action["next_page"])}; observed = {"active_page": after.get("active_page")}; ok = observed == expected
    elif action.get("control") == "submit-button":
        expected = {"modal": True}; observed = {"modal": after.get("modal")}; ok = observed == expected
    elif action.get("control") == "confirm-button":
        expected = {"submitted": True, "success_prefix": task["spec_public"]["success_label"]}; observed = {"submission": submission, "message": after.get("message")}; ok = bool(submission) and after.get("message", "").startswith(task["spec_public"]["success_label"])
    elif action["op"] == "report_result":
        expected = {"workflow": task["workflow"], "row_id": (task.get("target_row") or {}).get("id", ""), "values": task["values"]}
        observed = {"workflow": (submission or {}).get("workflow"), "row_id": (submission or {}).get("row_id"), "values": (submission or {}).get("values")}
        ok = observed == expected
    return {"check": "web_ops_state_v1", "expected": expected, "observed": observed, "step_verified": bool(ok), "invariants": {"fixture_present": True}}


def read_submission(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def collect_ops_episode(workflow, seed, headless=True, actor="scripted_expert", episode_id=None):
    from playwright.sync_api import sync_playwright
    task = generate_ops_task(workflow, seed, episode_id)
    episode_id = task["episode_id"]
    episode_dir = DATA_ROOT / "episodes" / task["family"] / episode_id
    episode_dir.mkdir(parents=True, exist_ok=True)
    (episode_dir / "observations").mkdir(exist_ok=True)
    state = FixtureState(); state.register_task(task)
    server, state, port = start_server(state)
    rng = random.Random(seed + 1301)
    viewport = {"width": 1080 + (seed % 4) * 90, "height": 830 + (seed % 3) * 50, "device_scale_factor": 1}
    started = utc_now(); decisions = []; timings = {"launch_ms": None, "actions": []}; error = None; final_ok = False
    try:
        t0 = monotonic_ms()
        with sync_playwright() as p:
            kwargs = {"headless": headless}
            executable = chrome_executable()
            if executable: kwargs["executable_path"] = executable
            browser = p.chromium.launch(**kwargs)
            timings["launch_ms"] = monotonic_ms() - t0
            page = browser.new_context(viewport={"width": viewport["width"], "height": viewport["height"]}, device_scale_factor=1).new_page()
            page.goto(f"http://127.0.0.1:{port}/ops?episode={episode_id}", wait_until="networkidle")
            planned = planned_ops_actions(task)
            submission = None; recent = []
            for step, action in enumerate(planned, 1):
                obs, mapping = capture_observation(page, episode_dir, episode_id, step, rng, viewport)
                if action["op"] in ("select", "type", "click") and action.get("control") not in mapping:
                    raise RuntimeError(f"missing control {action.get('control')}")
                dispatch_start = monotonic_ms()
                selector = f"[data-control='{action.get('control')}']" if action.get("control") else None
                if action["op"] == "select":
                    page.select_option(selector, action["value"])
                elif action["op"] == "type":
                    page.fill(selector, str(action["text"]))
                elif action.get("control") == "submit-button":
                    page.click(selector)
                    page.wait_for_selector("#modalback", state="visible", timeout=2500)
                elif action.get("control") == "confirm-button":
                    with page.expect_response(lambda resp: resp.url.endswith("/api/ops-submit") and resp.request.method == "POST", timeout=5000):
                        page.click(selector)
                    page.wait_for_timeout(120)
                elif action["op"] == "click":
                    page.click(selector)
                page.wait_for_timeout(50)
                dispatch_ms = monotonic_ms() - dispatch_start
                after = ops_state(page, task["spec_public"])
                submission = read_submission(state.export_dir / f"{episode_id}-ops-submission.json")
                check = ops_verify(task, action, after, submission)
                target = dict(action)
                if action["op"] in ("select", "type", "click"):
                    target["ref"] = mapping[action["control"]]
                    target["control_key"] = action["control"]
                for transient in ("control", "field", "next_page"):
                    target.pop(transient, None)
                rec = {
                    "schema_version": "slipstream.decision.v1", "decision_id": f"{episode_id}-d{step:02d}", "episode_id": episode_id, "step": step,
                    "input": {"goal": task["instruction"], "recent": recent[-4:], "observation": {k: obs[k] for k in ("frame_id", "image", "image_sha256", "size_px", "pixel_density", "coordinate_space", "controls", "capture_monotonic_ms")}},
                    "target": target,
                    "provenance": {"source_id": "generated:web_ops_fixture", "source_revision": "web_ops.v1", "primary_origin": "controlled_web", "actor": actor, "synthetic": True, "human_demonstration": False, "permission": "original_generated_fixture"},
                    "task": {"family": task["family"], "workflow": workflow, "seed": seed, "leakage_group": task["leakage_group"], "split_group": task["split_group"], "instruction_revision": 1, "coverage": {"app_family": "browser_operations", "skill": workflow, "difficulty": 4 if spec_is_wizard(task) or task.get("target_row") else 3, "modality": "web_ui", "loading_behavior": "wizard" if spec_is_wizard(task) else "async_modal", "correction_type": "none", "language": "en"}},
                    "audit_only": {"pre_frame": obs["frame_id"], "post_frame": None, "check": check["check"], "expected": check["expected"], "observed": check["observed"], "invariants": check["invariants"], "step_verified": check["step_verified"], "episode_verified": None, "grade": "A" if check["step_verified"] else "C", "timings": {"dispatch_ms": dispatch_ms}, "submission_sha256": sha256_bytes(json.dumps(submission, sort_keys=True).encode()) if submission else None},
                    "dedup": {"key": stable_hash({"family": task["family"], "goal": task["instruction"], "frame": obs["image_sha256"], "target": target, "step": step})},
                }
                decisions.append(rec)
                recent.append({k: v for k, v in target.items() if k in ("op", "ref", "value", "text", "result")})
                timings["actions"].append({"step": step, "op": action["op"], "dispatch_ms": dispatch_ms})
                if not check["step_verified"]: break
            final_ok = len(decisions) == len(planned) and all(d["audit_only"]["step_verified"] for d in decisions)
            for i, rec in enumerate(decisions):
                rec["audit_only"]["post_frame"] = decisions[i + 1]["input"]["observation"]["frame_id"] if i + 1 < len(decisions) else rec["input"]["observation"]["frame_id"]
                rec["audit_only"]["episode_verified"] = final_ok
                if not final_ok: rec["audit_only"]["grade"] = "C"
            browser.close()
    except Exception as exc:
        error = "".join(traceback.format_exception_only(type(exc), exc)).strip()
    finally:
        server.shutdown(); server.server_close()
    ended = utc_now()
    if decisions and not final_ok:
        for rec in decisions:
            rec["audit_only"]["episode_verified"] = False
            rec["audit_only"]["grade"] = "C"
    if decisions:
        payload = "".join(json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n" for row in decisions).encode("utf-8")
        write_bytes_atomic(episode_dir / "decisions.jsonl", payload)
    summary = {
        "schema_version": "slipstream.episode.v1", "episode_id": episode_id,
        "task": {"family": task["family"], "workflow": workflow, "seed": seed, "instruction": task["instruction"], "leakage_group": task["leakage_group"], "split_group": task["split_group"]},
        "actor": actor, "start": started, "end": ended, "termination_reason": "complete" if final_ok else ("error" if error else "verification_failed"), "final_verdict": "pass" if final_ok else "fail", "error": error,
        "decision_count": len(decisions), "accepted_decision_count": len(decisions) if final_ok else 0, "grade_counts": {"A": len(decisions) if final_ok else 0, "C": 0 if final_ok else len(decisions)}, "timings": timings,
    }
    write_json_atomic(episode_dir / "episode.json", summary)
    return {"episode_id": episode_id, "ok": final_ok, "decisions": len(decisions) if final_ok else 0, "error": error, "path": str(episode_dir.relative_to(PROJECT_ROOT))}


def spec_is_wizard(task):
    return bool(task["spec_public"].get("wizard"))


def _ops_seed_worker(args):
    workflow, seed, headless = args
    return collect_ops_episode(workflow, seed, headless=headless)


def collect_ops_batch(workflow, episodes=20, start_seed=300000, headless=True, workers=1):
    seeds = [start_seed + i * 43 for i in range(episodes)]
    if workers and workers > 1 and episodes > 1:
        import multiprocessing as mp
        ctx = mp.get_context("spawn")
        with ctx.Pool(processes=min(workers, episodes)) as pool:
            results = pool.map(_ops_seed_worker, [(workflow, s, headless) for s in seeds])
    else:
        results = [collect_ops_episode(workflow, s, headless=headless) for s in seeds]
    return {"workflow": workflow, "episodes": len(results), "ok_episodes": sum(r["ok"] for r in results), "accepted_decisions": sum(r["decisions"] for r in results), "workers": workers, "results": results}
