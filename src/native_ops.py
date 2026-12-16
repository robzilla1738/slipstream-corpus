import json
import os
import random
import re
import subprocess
import time
import traceback
from pathlib import Path

from native_textedit import capture_screen, osascript, require_osascript
from util import DATA_ROOT, PROJECT_ROOT, monotonic_ms, sha256_bytes, stable_hash, utc_now, write_bytes_atomic, write_json_atomic
from feedback import execution_feedback, step_outcome

APP_SOURCE = PROJECT_ROOT / "fixtures" / "native" / "NativeOps.swift"
APP_BINARY = PROJECT_ROOT / "state" / "native-ops-bin" / "NativeOps"
GLOBAL_CONTROL_CACHE = {}

ASSETS = ["Pump P-101", "Air handler AHU-4", "Generator G-2", "Boiler B-7", "Lift L-12", "Compressor C-3"]
TECHS = ["A. Rivera", "M. Chen", "S. Patel", "J. Okafor", "L. Brooks"]
LOCATIONS = ["Level B1", "Level 1", "Level 2", "Roof", "Yard", "Warehouse"]
EMPLOYEES = ["E. Brooks", "J. Smith", "N. Garcia", "R. Patel", "S. Wong"]
ACCOUNTS = ["100-Operations", "210-Capital", "305-Maintenance", "420-Project", "510-Contingency"]
VENDORS = ["Northstar Electric", "Beacon Plumbing", "Summit HVAC", "Ironclad Supply", "Canyon Materials"]


def ensure_ops_binary():
    APP_BINARY.parent.mkdir(parents=True, exist_ok=True)
    if not (APP_BINARY.exists() and APP_BINARY.stat().st_mtime >= APP_SOURCE.stat().st_mtime):
        proc = subprocess.run(["swiftc", str(APP_SOURCE), "-o", str(APP_BINARY), "-framework", "Cocoa"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
        if proc.returncode != 0:
            raise RuntimeError("NativeOps compile failed: " + proc.stderr.decode("utf-8", "replace")[-1000:])
    for lane in ("A", "B", "C", "D", "E"):
        lane_bin = lane_binary(lane)
        if (not lane_bin.exists()) or lane_bin.stat().st_mtime < APP_BINARY.stat().st_mtime:
            import shutil
            shutil.copy2(str(APP_BINARY), str(lane_bin))
    return APP_BINARY


def lane_binary(lane):
    return APP_BINARY.parent / ("NativeOps" + lane)


def lane_proc_name(lane):
    return "NativeOps" + lane if lane else "NativeOps"


def slug(value):
    return "".join(c.lower() if c.isalnum() else "-" for c in str(value)).strip("-")


def fld(key, label, typ, options=None, initial="", initial_bool=False):
    return {"key": key, "label": label, "type": typ, "options": options or [], "initial": initial, "initial_bool": initial_bool}


WORKFLOWS = {
    "native_maintenance_window": {
        "title": "Native Maintenance Planner", "submit": "Create maintenance window",
        "fields": [fld("asset", "Asset", "text"), fld("technician", "Technician", "text"), fld("date", "Start date", "text"), fld("priority", "Priority", "radio", ["Routine", "Urgent", "Critical"]), fld("access_note", "Access note", "text")],
    },
    "native_inventory_adjustment": {
        "title": "Native Inventory Adjustment", "submit": "Post adjustment",
        "fields": [fld("item", "Item", "text"), fld("counted", "Counted quantity", "text"), fld("reason", "Variance reason", "radio", ["Miscount", "Damage", "Transfer"]), fld("note", "Inventory note", "text")],
    },
    "native_safety_permit": {
        "title": "Native Safety Permit", "submit": "Issue permit",
        "fields": [fld("location", "Location", "text"), fld("crew", "Crew lead", "text"), fld("date", "Permit date", "text"), fld("risk", "Risk level", "radio", ["Low", "Medium", "High"]), fld("barricaded", "Area barricaded", "checkbox")],
    },
    "native_equipment_checkout": {
        "title": "Native Equipment Checkout", "submit": "Record checkout",
        "fields": [fld("equipment", "Equipment", "text"), fld("borrower", "Borrower", "text"), fld("return_date", "Return date", "text"), fld("condition", "Condition", "radio", ["Good", "Worn", "Inspect"]), fld("accessories", "Accessories complete", "checkbox")],
    },
    "native_budget_transfer": {
        "title": "Native Budget Transfer", "submit": "Approve transfer",
        "fields": [fld("from_account", "From account", "text"), fld("to_account", "To account", "text"), fld("amount", "Amount", "text"), fld("effective_date", "Effective date", "text"), fld("justification", "Justification", "text")],
    },
    "native_access_review": {
        "title": "Native Access Review", "submit": "Record access review",
        "fields": [fld("user", "User", "text"), fld("system", "System", "text"), fld("review_date", "Review date", "text"), fld("decision", "Decision", "radio", ["Approve", "Modify", "Revoke"]), fld("notes", "Review note", "text")],
    },
    "native_quality_checklist": {
        "title": "Native Quality Checklist", "submit": "Submit inspection",
        "fields": [fld("area", "Area", "text"), fld("inspector", "Inspector", "text"), fld("result", "Result", "radio", ["Pass", "Notes", "Fail"]), fld("measurements", "Measurements checked", "checkbox"), fld("photos", "Photos attached", "checkbox"), fld("notes", "Inspection note", "text")],
    },
    "native_purchase_request": {
        "title": "Native Purchase Request", "submit": "Submit purchase request",
        "fields": [fld("vendor", "Vendor", "text"), fld("item", "Item", "text"), fld("quantity", "Quantity", "text"), fld("account", "Budget account", "text"), fld("urgency", "Urgency", "radio", ["Standard", "Expedite", "Emergency"]), fld("needed", "Needed date", "text")],
    },
}


def native_entry(title, submit, fields, instruction_template, text_values):
    return {"title": title, "submit": submit, "fields": fields, "instruction_template": instruction_template, "text_values": text_values}


EXTRA_WORKFLOWS = {
    "native_submittal_review": native_entry("Native Submittal Review", "Record submittal review", [fld("submittal_id", "Submittal ID", "text"), fld("spec_section", "Specification section", "text"), fld("decision", "Decision", "radio", ["Approved", "Noted", "Resubmit"]), fld("reviewer", "Reviewer", "text"), fld("review_date", "Review date", "text"), fld("comments", "Comments", "text")], "In the native submittal review app, record submittal {submittal_id} for {spec_section}. Decision {decision}, reviewer {reviewer}, date {review_date}. Comments: {comments}", {"submittal_id": ["SUB-104-A", "SUB-218-C", "SUB-330-B"], "spec_section": ["03 30 00 concrete", "23 05 93 testing", "26 05 19 conductors"], "comments": ["No exceptions beyond noted dimensions.", "Resubmit installation clearances.", "Coordinate finish before fabrication."]}),
    "native_rfi_log": native_entry("Native RFI Log", "Submit RFI response", [fld("rfi_number", "RFI number", "text"), fld("priority", "Priority", "radio", ["Informational", "Important", "Critical"]), fld("responder", "Responder", "text"), fld("due_date", "Due date", "text"), fld("answer", "Response", "text")], "In the native RFI log, answer {rfi_number} with {priority} priority. Responder {responder}, due {due_date}. Response: {answer}", {"rfi_number": ["RFI-041", "RFI-117", "RFI-289"], "answer": ["Use revised detail A-501.", "Confirm routing before rough-in.", "Specified finish remains unchanged."]}),
    "native_change_estimate": native_entry("Native Change Estimate", "Submit change estimate", [fld("scope", "Scope summary", "text"), fld("labor_hours", "Labor hours", "text"), fld("material_cost", "Material cost", "text"), fld("cost_code", "Cost code", "text"), fld("schedule_impact", "Schedule impact", "radio", ["None", "Short", "Extended"]), fld("assumptions", "Assumptions", "text")], "In the native change estimate app, price scope: {scope} Use {labor_hours} labor hours, material ${material_cost}, cost code {cost_code}, impact {schedule_impact}. Assumptions: {assumptions}", {"scope": ["Add isolation valves", "Relocate panel feeder", "Patch shaft wall opening"], "assumptions": ["Normal hours and clear access.", "No premium time included.", "Owner equipment arrives first."]}),
    "native_delivery_ticket": native_entry("Native Delivery Ticket", "Schedule delivery", [fld("material", "Material", "text"), fld("quantity", "Quantity", "text"), fld("delivery_date", "Delivery date", "text"), fld("location", "Delivery location", "text"), fld("lift_required", "Lift required", "checkbox"), fld("receiving_notes", "Receiving notes", "text")], "In the native delivery ticket app, schedule {quantity} units of {material} for {location} on {delivery_date}. Mark lift required and notes: {receiving_notes}", {"material": ["pipe insulation", "door hardware", "air handlers", "precast panels"], "receiving_notes": ["Inspect packaging before acceptance.", "Stage indoors away from traffic.", "Coordinate crane one day ahead."]}),
    "native_toolbox_talk": native_entry("Native Toolbox Talk", "Save toolbox talk", [fld("topic", "Topic", "text"), fld("talk_date", "Talk date", "text"), fld("presenter", "Presenter", "text"), fld("attendee_count", "Attendee count", "text"), fld("questions", "Questions raised", "text"), fld("followup_required", "Follow-up required", "checkbox")], "In the native toolbox talk app, record {topic} on {talk_date}, presenter {presenter}, {attendee_count} attendees. Mark follow-up required. Questions: {questions}", {"topic": ["ladder inspection", "silica dust control", "lift shutdown zones", "hot work permits"], "questions": ["Who inspects ladders after rain?", "Where is the exposure plan posted?", "Can operators enter during testing?"]}),
    "native_hazard_analysis": native_entry("Native Hazard Analysis", "Save hazard analysis", [fld("task_name", "Task", "text"), fld("location", "Location", "text"), fld("analysis_date", "Analysis date", "text"), fld("risk_level", "Initial risk", "radio", ["Low", "Medium", "High"]), fld("controls", "Controls", "text"), fld("ppe_verified", "PPE verified", "checkbox")], "In the native hazard analysis app, analyze {task_name} at {location} dated {analysis_date}. Risk {risk_level}; verify PPE. Controls: {controls}", {"task_name": ["overhead drilling", "hot work", "material hoist operation", "roof edge inspection"], "controls": ["Use face shield and barricades.", "Maintain fire watch.", "Establish exclusion zone."]}),
    "native_permit_closeout": native_entry("Native Permit Closeout", "Close permit", [fld("permit_number", "Permit number", "text"), fld("close_date", "Close date", "text"), fld("area_clean", "Area clean", "checkbox"), fld("inspection_result", "Inspection result", "radio", ["Pass", "Conditional", "Fail"]), fld("inspector", "Inspector", "text"), fld("closeout_notes", "Closeout notes", "text")], "In the native permit closeout app, close permit {permit_number} on {close_date}. Confirm area clean, inspection {inspection_result}, inspector {inspector}. Notes: {closeout_notes}", {"permit_number": ["HW-104", "EX-219", "CF-332"], "closeout_notes": ["Area released without exceptions.", "Conditional closeout pending signage.", "Final inspection accepted."]}),
    "native_punch_assignment": native_entry("Native Punch Assignment", "Assign correction", [fld("item_number", "Punch item", "text"), fld("location", "Location", "text"), fld("assignee", "Assignee", "text"), fld("due_date", "Due date", "text"), fld("priority", "Priority", "radio", ["Routine", "High", "Critical"]), fld("instructions", "Instructions", "text")], "In the native punch assignment app, assign item {item_number} at {location} to {assignee}, due {due_date}, priority {priority}. Instructions: {instructions}", {"item_number": ["PL-018", "PL-127", "PL-342"], "instructions": ["Replace corner bead and repaint.", "Adjust closer and verify latch.", "Clean diffuser and replace screw."]}),
    "native_document_control": native_entry("Native Document Control", "Register document", [fld("document_number", "Document number", "text"), fld("revision", "Revision", "text"), fld("discipline", "Discipline", "radio", ["Architectural", "Mechanical", "Electrical"]), fld("status", "Status", "radio", ["Construction", "Review", "Superseded"]), fld("received_date", "Received date", "text"), fld("distribution_notes", "Distribution notes", "text")], "In the native document control app, register {document_number} revision {revision}, discipline {discipline}, status {status}, received {received_date}. Notes: {distribution_notes}", {"document_number": ["A-601", "M-242", "E-118"], "revision": ["R1", "R3", "C2"], "distribution_notes": ["Notify field engineering.", "Replace prior field set.", "Route to coordination leads."]}),
    "native_drawing_release": native_entry("Native Drawing Release", "Release drawing revision", [fld("drawing", "Drawing", "text"), fld("revision", "Revision", "text"), fld("release_date", "Release date", "text"), fld("clouded", "Changes clouded", "checkbox"), fld("narrative", "Revision narrative", "text"), fld("distribution", "Distribution", "radio", ["Internal", "Field", "Team"])], "In the native drawing release app, release {drawing} revision {revision} on {release_date}. Confirm clouded changes, distribution {distribution}. Narrative: {narrative}", {"drawing": ["S-301", "A-420", "M-130"], "revision": ["R2", "R5", "ASI-7"], "narrative": ["Revised framing around opening.", "Updated shaft lining.", "Moved diffusers around sprinklers."]}),
    "native_commissioning_test": native_entry("Native Commissioning Test", "Submit test record", [fld("system", "System", "text"), fld("test_date", "Test date", "text"), fld("technician", "Technician", "text"), fld("result", "Result", "radio", ["Pass", "Exception", "Fail"]), fld("retest_required", "Retest required", "checkbox"), fld("readings", "Measured readings", "text")], "In the native commissioning app, record {system} test on {test_date} by {technician}. Result {result}; mark retest required. Readings: {readings}", {"system": ["AHU-4 airflow", "damper FSD-12", "hot water loop"], "readings": ["Supply 1480 cfm, return 1320 cfm.", "Damper closes in four seconds.", "Loop stable at 121 F."]}),
    "native_warranty_claim": native_entry("Native Warranty Claim", "Submit warranty claim", [fld("asset", "Asset", "text"), fld("install_date", "Install date", "text"), fld("failure_date", "Failure date", "text"), fld("vendor", "Vendor", "text"), fld("severity", "Severity", "radio", ["Minor", "Operational", "Critical"]), fld("description", "Failure description", "text")], "In the native warranty claim app, submit claim for {asset}, installed {install_date}, failed {failure_date}, vendor {vendor}, severity {severity}. Description: {description}", {"asset": ["pump P-8", "exhaust fan REF-3", "door operator DO-2"], "description": ["Bearing noise returned.", "Fan intermittently fails to start.", "Operator stops before closing."]}),
    "native_training_record": native_entry("Native Training Record", "Save training record", [fld("employee", "Employee", "text"), fld("course", "Course", "text"), fld("completion_date", "Completion date", "text"), fld("expires_date", "Expiration date", "text"), fld("verification_method", "Verification", "radio", ["Certificate", "Instructor", "Transcript"]), fld("notes", "Compliance notes", "text")], "In the native training record app, record {course} for {employee}, completed {completion_date}, expires {expires_date}, verification {verification_method}. Notes: {notes}", {"course": ["OSHA 30", "aerial lift operator", "first aid CPR", "silica awareness"], "notes": ["Certificate stored in file.", "Instructor roster verified.", "Transcript imported."]}),
    "native_procurement_expedite": native_entry("Native Procurement Expediting", "Record expediting action", [fld("po_number", "Purchase order", "text"), fld("vendor", "Vendor", "text"), fld("promised_date", "Promised date", "text"), fld("expedite_level", "Expedite level", "radio", ["Monitor", "Call", "Escalate"]), fld("freight_upgrade", "Upgrade freight", "checkbox"), fld("notes", "Expediting notes", "text")], "In the native procurement expediting app, expedite {po_number} from {vendor}, promised {promised_date}. Level {expedite_level}; mark freight upgrade. Notes: {notes}", {"po_number": ["PO-7814", "PO-8820", "PO-9142"], "notes": ["Fabrication is on schedule.", "Escalate if ship date slips.", "Freight upgrade required."]}),
    "native_payment_review": native_entry("Native Payment Review", "Record payment review", [fld("application_number", "Application number", "text"), fld("period_end", "Period ending", "text"), fld("percent_complete", "Percent complete", "text"), fld("retainage_verified", "Retainage verified", "checkbox"), fld("status", "Review status", "radio", ["Recommend", "Hold", "Reject"]), fld("notes", "Review notes", "text")], "In the native payment review app, review application {application_number} ending {period_end}. Enter {percent_complete} percent, verify retainage, status {status}. Notes: {notes}", {"application_number": ["PA-07", "PA-11", "PA-18"], "notes": ["Backup matches quantities.", "Hold pending certified payroll.", "Retainage matches contract."]}),
    "native_workforce_assignment": native_entry("Native Workforce Assignment", "Save assignment", [fld("employee", "Employee", "text"), fld("crew", "Crew", "radio", ["Crew A", "Crew B", "Crew C"]), fld("start_date", "Start date", "text"), fld("duration_days", "Duration days", "text"), fld("shift", "Shift", "radio", ["Day", "Swing", "Night"]), fld("notes", "Assignment notes", "text")], "In the native workforce assignment app, assign {employee} to {crew} starting {start_date} for {duration_days} days on {shift} shift. Notes: {notes}", {"notes": ["Verify orientation first.", "Pair with lead for first week.", "Covers weather recovery work."]}),
    "native_material_receiving": native_entry("Native Material Receiving", "Record material receipt", [fld("material", "Material", "text"), fld("po_number", "Purchase order", "text"), fld("received_date", "Received date", "text"), fld("quantity", "Quantity", "text"), fld("condition", "Condition", "radio", ["Accept", "Damaged", "Partial"]), fld("notes", "Receiving notes", "text")], "In the native material receiving app, receive {quantity} units of {material} on purchase order {po_number}, date {received_date}, condition {condition}. Notes: {notes}", {"material": ["pipe insulation", "door hardware", "air filters"], "notes": ["Packaging intact.", "One carton damaged.", "Partial shipment accepted."]}),
    "native_equipment_service": native_entry("Native Equipment Service", "Save equipment service", [fld("equipment", "Equipment", "text"), fld("service_date", "Service date", "text"), fld("hours", "Meter hours", "text"), fld("service_type", "Service type", "radio", ["Inspection", "Repair", "Calibration"]), fld("returned", "Returned to service", "checkbox"), fld("notes", "Service notes", "text")], "In the native equipment service app, log {service_type} for {equipment} on {service_date} at {hours} hours. Mark returned to service. Notes: {notes}", {"equipment": ["core drill CD-4", "scissor lift SL-2", "generator G-7"], "notes": ["No defects found.", "Replaced brushes and tested.", "Calibration sticker updated."]}),
    "native_contract_closeout": native_entry("Native Contract Closeout", "Close contract", [fld("contract_id", "Contract", "text"), fld("vendor", "Vendor", "text"), fld("close_date", "Close date", "text"), fld("final_payment_verified", "Final payment verified", "checkbox"), fld("result", "Closeout result", "radio", ["Complete", "Conditional", "Disputed"]), fld("notes", "Closeout notes", "text")], "In the native contract closeout app, close contract {contract_id} with {vendor} on {close_date}. Verify final payment, result {result}. Notes: {notes}", {"contract_id": ["CT-410", "CT-522", "CT-730"], "notes": ["All lien releases received.", "Warranty letter pending.", "Final quantities reconciled."]}),
    "native_incident_investigation": native_entry("Native Incident Investigation", "Save investigation", [fld("incident_id", "Incident ID", "text"), fld("investigator", "Investigator", "text"), fld("root_cause", "Root cause", "radio", ["Planning", "Training", "Equipment"]), fld("classification", "Classification", "radio", ["First aid", "Recordable", "Near miss"]), fld("actions_closed", "Actions closed", "checkbox"), fld("corrective_actions", "Corrective actions", "text")], "In the native incident investigation app, investigate {incident_id}, investigator {investigator}. Root cause {root_cause}, classification {classification}; mark actions closed. Actions: {corrective_actions}", {"incident_id": ["INC-009", "INC-044", "INC-108"], "corrective_actions": ["Retrain crew and add checkpoint.", "Replace guard and update procedure.", "Increase lighting and revise route."]}),
    "native_patient_intake_verification": native_entry("Native Patient Intake Verification", "Verify intake", [fld("patient_id", "Patient ID", "text"), fld("review_date", "Review date", "text"), fld("coverage_status", "Coverage status", "radio", ["Verified", "Pending", "Exception"]), fld("documents_complete", "Documents complete", "checkbox"), fld("notes", "Verification notes", "text")], "In the native patient intake app, verify synthetic patient {patient_id} on {review_date}. Status {coverage_status}; mark documents complete. Notes: {notes}", {"patient_id": ["PT-1042", "PT-1188", "PT-1290"], "notes": ["Synthetic intake persona only.", "Eligibility response matched.", "Missing document notice generated."]}),
    "native_medication_count": native_entry("Native Medication Count", "Reconcile count", [fld("medication_id", "Medication ID", "text"), fld("counted_quantity", "Counted quantity", "text"), fld("count_date", "Count date", "text"), fld("variance_reason", "Variance reason", "radio", ["None", "Waste", "Miscount"]), fld("second_verifier", "Second verifier", "checkbox"), fld("notes", "Count notes", "text")], "In the native medication count app, reconcile {medication_id}, quantity {counted_quantity}, date {count_date}, reason {variance_reason}. Mark second verifier. Notes: {notes}", {"medication_id": ["MED-104", "MED-118", "MED-131"], "notes": ["Synthetic inventory only.", "Waste log cross-referenced.", "Recount matched expected quantity."]}),
    "native_lab_sample_accession": native_entry("Native Lab Sample Accession", "Save accession", [fld("sample_id", "Sample ID", "text"), fld("accession_date", "Accession date", "text"), fld("priority", "Priority", "radio", ["Routine", "Urgent", "STAT"]), fld("chain_sealed", "Chain sealed", "checkbox"), fld("notes", "Accession notes", "text")], "In the native lab accession app, accession sample {sample_id} on {accession_date}, priority {priority}. Mark chain sealed. Notes: {notes}", {"sample_id": ["LAB-1042", "LAB-1188", "LAB-1290"], "notes": ["Container integrity checked.", "No patient identity included.", "Refrigerated storage required."]}),
    "native_sterilization_cycle": native_entry("Native Sterilization Cycle", "Record cycle", [fld("load_id", "Load ID", "text"), fld("cycle_date", "Cycle date", "text"), fld("cycle_result", "Cycle result", "radio", ["Pass", "Retest", "Fail"]), fld("indicator_verified", "Indicator verified", "checkbox"), fld("notes", "Cycle notes", "text")], "In the native sterilization app, record load {load_id} on {cycle_date}, result {cycle_result}. Mark indicator verified. Notes: {notes}", {"load_id": ["ST-104", "ST-118", "ST-131"], "notes": ["Biological indicator incubated.", "Printout reviewed.", "Load released after pass."]}),
    "native_bed_turnover": native_entry("Native Bed Turnover", "Assign turnover", [fld("room_id", "Room ID", "text"), fld("assignee", "Assignee", "text"), fld("due_time", "Due time", "text"), fld("cleaning_level", "Cleaning level", "radio", ["Standard", "Isolation", "Terminal"]), fld("linen_ready", "Linen ready", "checkbox"), fld("notes", "Turnover notes", "text")], "In the native bed turnover app, assign room {room_id} to {assignee}, due {due_time}, level {cleaning_level}. Mark linen ready. Notes: {notes}", {"room_id": ["RM-204", "RM-311", "RM-418"], "notes": ["Discharge confirmed.", "Isolation signage required.", "Supervisor inspection requested."]}),
    "native_credential_review": native_entry("Native Credential Review", "Record review", [fld("employee", "Employee", "text"), fld("credential_id", "Credential ID", "text"), fld("expires_date", "Expiration date", "text"), fld("decision", "Decision", "radio", ["Clear", "Reminder", "Restrict"]), fld("verification_complete", "Verification complete", "checkbox"), fld("notes", "Review notes", "text")], "In the native credential review app, review {credential_id} for {employee}, expiring {expires_date}. Decision {decision}; mark verification complete. Notes: {notes}", {"credential_id": ["CR-104", "CR-118", "CR-131"], "notes": ["Primary source verification queued.", "Synthetic staff persona only.", "Department reminder scheduled."]}),
    "native_classroom_repair": native_entry("Native Classroom Repair", "Submit repair", [fld("room_id", "Room ID", "text"), fld("reported_date", "Reported date", "text"), fld("equipment", "Equipment", "text"), fld("priority", "Priority", "radio", ["Routine", "High", "Emergency"]), fld("notes", "Repair notes", "text")], "In the native classroom repair app, submit repair for {equipment} in {room_id}, reported {reported_date}, priority {priority}. Notes: {notes}", {"room_id": ["Room 104", "Lab 2", "Room 311"], "equipment": ["projector", "document camera", "network outlet"], "notes": ["Class impacted until repair.", "Temporary cart assigned.", "No safety hazard observed."]}),
    "native_student_record_correction": native_entry("Native Student Record Correction", "Approve correction", [fld("record_id", "Record ID", "text"), fld("correction_date", "Correction date", "text"), fld("correction_type", "Correction type", "radio", ["Grade", "Attendance", "Schedule"]), fld("approval", "Approval", "radio", ["Approve", "Hold", "Reject"]), fld("notes", "Correction notes", "text")], "In the native student records app, process correction {record_id} on {correction_date}, type {correction_type}, approval {approval}. Notes: {notes}", {"record_id": ["SR-1042", "SR-1188", "SR-1290"], "notes": ["Synthetic student record only.", "Registrar approval attached.", "Audit note preserved."]}),
    "native_exam_accommodation": native_entry("Native Exam Accommodation", "Schedule accommodation", [fld("student_id", "Student ID", "text"), fld("exam_date", "Exam date", "text"), fld("accommodation", "Accommodation", "radio", ["Extended time", "Separate room", "Reader"]), fld("room_id", "Room ID", "text"), fld("notes", "Scheduling notes", "text")], "In the native exam accommodation app, schedule {student_id} on {exam_date}, accommodation {accommodation}, room {room_id}. Notes: {notes}", {"student_id": ["STU-1042", "STU-1188", "STU-1290"], "room_id": ["Testing 1", "Testing 2", "Room 118"], "notes": ["Synthetic student persona only.", "Proctor assignment pending.", "Accommodation plan verified."]}),
    "native_library_inventory": native_entry("Native Library Inventory", "Save inventory", [fld("asset_id", "Asset ID", "text"), fld("inventory_date", "Inventory date", "text"), fld("location", "Location", "text"), fld("condition", "Condition", "radio", ["Good", "Repair", "Missing"]), fld("notes", "Inventory notes", "text")], "In the native library inventory app, record asset {asset_id} at {location} on {inventory_date}, condition {condition}. Notes: {notes}", {"asset_id": ["LIB-1042", "LIB-1188", "LIB-1290"], "notes": ["Barcode scan matched.", "Repair bin used.", "Missing-item report queued."]}),
    "native_shipment_exception": native_entry("Native Shipment Exception", "Resolve exception", [fld("shipment_id", "Shipment ID", "text"), fld("exception_date", "Exception date", "text"), fld("exception_type", "Exception type", "radio", ["Delay", "Damage", "Address"]), fld("resolution", "Resolution", "radio", ["Reroute", "Claim", "Redelivery"]), fld("notes", "Exception notes", "text")], "In the native shipment exception app, resolve {shipment_id} on {exception_date}, type {exception_type}, resolution {resolution}. Notes: {notes}", {"shipment_id": ["SH-1042", "SH-1188", "SH-1290"], "notes": ["Customer notification drafted.", "Carrier trace attached.", "Warehouse instructed to hold."]}),
    "native_dock_appointment": native_entry("Native Dock Appointment", "Schedule appointment", [fld("carrier_id", "Carrier ID", "text"), fld("appointment_date", "Appointment date", "text"), fld("dock", "Dock", "radio", ["Dock 1", "Dock 2", "Dock 3"]), fld("load_type", "Load type", "radio", ["Inbound", "Outbound", "Transfer"]), fld("notes", "Appointment notes", "text")], "In the native dock scheduling app, schedule carrier {carrier_id} on {appointment_date}, {dock}, load {load_type}. Notes: {notes}", {"carrier_id": ["CAR-104", "CAR-118", "CAR-131"], "notes": ["Driver check-in instructions sent.", "Pallet count estimated.", "Appointment window confirmed."]}),
    "native_cycle_count_approval": native_entry("Native Cycle Count Approval", "Approve count", [fld("count_id", "Count ID", "text"), fld("count_date", "Count date", "text"), fld("variance_quantity", "Variance quantity", "text"), fld("decision", "Decision", "radio", ["Approve", "Recount", "Escalate"]), fld("notes", "Approval notes", "text")], "In the native cycle count app, process count {count_id} on {count_date}, variance {variance_quantity}, decision {decision}. Notes: {notes}", {"count_id": ["CC-1042", "CC-1188", "CC-1290"], "notes": ["Bin location verified.", "Recount variance explained.", "Inventory adjustment posted."]}),
    "native_hazmat_checklist": native_entry("Native Hazmat Checklist", "Complete checklist", [fld("shipment_id", "Shipment ID", "text"), fld("checklist_date", "Checklist date", "text"), fld("hazard_class", "Hazard class", "radio", ["Class 3", "Class 8", "Class 9"]), fld("labels_verified", "Labels verified", "checkbox"), fld("notes", "Checklist notes", "text")], "In the native hazmat checklist app, complete shipment {shipment_id} on {checklist_date}, class {hazard_class}. Mark labels verified. Notes: {notes}", {"shipment_id": ["HZ-1042", "HZ-1188", "HZ-1290"], "notes": ["Training certificate current.", "Segregation reviewed.", "Emergency response information attached."]}),
    "native_route_deviation": native_entry("Native Route Deviation", "Review deviation", [fld("route_id", "Route ID", "text"), fld("review_date", "Review date", "text"), fld("deviation_type", "Deviation type", "radio", ["Weather", "Traffic", "Customer request"]), fld("decision", "Decision", "radio", ["Approve", "Explain", "Escalate"]), fld("notes", "Deviation notes", "text")], "In the native route deviation app, review route {route_id} on {review_date}, type {deviation_type}, decision {decision}. Notes: {notes}", {"route_id": ["RT-104", "RT-118", "RT-131"], "notes": ["Telematics evidence reviewed.", "Service window impact noted.", "Dispatcher approval recorded."]}),
    "native_incident_escalation": native_entry("Native Incident Escalation", "Escalate incident", [fld("incident_id", "Incident ID", "text"), fld("reported_date", "Reported date", "text"), fld("severity", "Severity", "radio", ["Low", "High", "Critical"]), fld("assignee", "Assignee", "text"), fld("notes", "Escalation notes", "text")], "In the native incident escalation app, escalate {incident_id}, reported {reported_date}, severity {severity}, assignee {assignee}. Notes: {notes}", {"incident_id": ["INC-4410", "INC-4522", "INC-4631"], "notes": ["Service restoration underway.", "Executive notification sent.", "Bridge notes attached."]}),
    "native_access_deprovisioning": native_entry("Native Access Deprovisioning", "Complete deprovisioning", [fld("employee", "Employee", "text"), fld("system", "System", "text"), fld("effective_date", "Effective date", "text"), fld("ticket_verified", "Ticket verified", "checkbox"), fld("notes", "Deprovisioning notes", "text")], "In the native access deprovisioning app, remove {employee} from {system} effective {effective_date}. Mark ticket verified. Notes: {notes}", {"system": ["document vault", "finance console", "lab inventory"], "notes": ["Synthetic user persona only.", "Manager approval matched.", "Access removal confirmed."]}),
    "native_backup_remediation": native_entry("Native Backup Remediation", "Record remediation", [fld("job_id", "Backup job ID", "text"), fld("failure_date", "Failure date", "text"), fld("failure_type", "Failure type", "radio", ["Disk full", "Network", "Credential"]), fld("remediation", "Remediation", "radio", ["Retry", "Reconfigure", "Escalate"]), fld("notes", "Remediation notes", "text")], "In the native backup remediation app, process job {job_id}, failure {failure_date}, type {failure_type}, remediation {remediation}. Notes: {notes}", {"job_id": ["BKP-1042", "BKP-1188", "BKP-1290"], "notes": ["Synthetic infrastructure only.", "Retry window scheduled.", "Capacity alert opened."]}),
    "native_certificate_renewal": native_entry("Native Certificate Renewal", "Submit renewal", [fld("certificate_id", "Certificate ID", "text"), fld("expires_date", "Expiration date", "text"), fld("owner", "Owner", "text"), fld("renewal_type", "Renewal type", "radio", ["Auto", "Manual", "Replace"]), fld("notes", "Renewal notes", "text")], "In the native certificate renewal app, renew {certificate_id}, expiring {expires_date}, owner {owner}, type {renewal_type}. Notes: {notes}", {"certificate_id": ["CERT-104", "CERT-118", "CERT-131"], "owner": ["platform team", "network team", "security team"], "notes": ["Change window approved.", "CSR generated locally.", "Deployment validation required."]}),
    "native_invoice_match": native_entry("Native Invoice Match", "Record match", [fld("invoice_id", "Invoice ID", "text"), fld("match_date", "Match date", "text"), fld("match_result", "Match result", "radio", ["Match", "Variance", "Exception"]), fld("variance_amount", "Variance amount", "text"), fld("notes", "Match notes", "text")], "In the native invoice match app, match invoice {invoice_id} on {match_date}, result {match_result}, variance ${variance_amount}. Notes: {notes}", {"invoice_id": ["INV-1042", "INV-1188", "INV-1290"], "notes": ["Receipt quantity matched.", "Tax variance under threshold.", "Vendor clarification requested."]}),
    "native_expense_exception": native_entry("Native Expense Exception", "Review exception", [fld("expense_id", "Expense ID", "text"), fld("review_date", "Review date", "text"), fld("exception_type", "Exception type", "radio", ["Receipt", "Policy", "Amount"]), fld("decision", "Decision", "radio", ["Approve", "Explain", "Reject"]), fld("notes", "Review notes", "text")], "In the native expense exception app, review {expense_id} on {review_date}, type {exception_type}, decision {decision}. Notes: {notes}", {"expense_id": ["EXP-1042", "EXP-1188", "EXP-1290"], "notes": ["Synthetic employee expense only.", "Policy citation attached.", "Manager justification sufficient."]}),
    "native_deposit_reconciliation": native_entry("Native Deposit Reconciliation", "Reconcile deposit", [fld("deposit_id", "Deposit ID", "text"), fld("deposit_date", "Deposit date", "text"), fld("amount", "Amount", "text"), fld("result", "Result", "radio", ["Matched", "Variance", "Investigate"]), fld("notes", "Reconciliation notes", "text")], "In the native deposit reconciliation app, reconcile {deposit_id} on {deposit_date}, amount ${amount}, result {result}. Notes: {notes}", {"deposit_id": ["DEP-1042", "DEP-1188", "DEP-1290"], "notes": ["Bank reference matched.", "Cashier batch verified.", "Variance investigation opened."]}),
    "native_asset_disposal": native_entry("Native Asset Disposal", "Approve disposal", [fld("asset_id", "Asset ID", "text"), fld("disposal_date", "Disposal date", "text"), fld("method", "Method", "radio", ["Recycle", "Donate", "Scrap"]), fld("data_sanitized", "Data sanitized", "checkbox"), fld("notes", "Disposal notes", "text")], "In the native asset disposal app, dispose asset {asset_id} on {disposal_date}, method {method}. Mark data sanitized. Notes: {notes}", {"asset_id": ["AST-1042", "AST-1188", "AST-1290"], "notes": ["Serial number verified.", "Certificate of destruction pending.", "Finance gain/loss posted."]}),
    "native_lease_offer": native_entry("Native Lease Offer", "Record offer", [fld("unit_id", "Unit ID", "text"), fld("offer_date", "Offer date", "text"), fld("monthly_rent", "Monthly rent", "text"), fld("term", "Term", "radio", ["6 months", "12 months", "18 months"]), fld("notes", "Offer notes", "text")], "In the native lease offer app, record offer for {unit_id} on {offer_date}, rent ${monthly_rent}, term {term}. Notes: {notes}", {"unit_id": ["Unit 204", "Unit 311", "Unit B-18"], "notes": ["Concession not included.", "Synthetic prospect only.", "Offer expiration set."]}),
    "native_tenant_triage": native_entry("Native Tenant Triage", "Triage request", [fld("request_id", "Request ID", "text"), fld("reported_date", "Reported date", "text"), fld("category", "Category", "radio", ["HVAC", "Plumbing", "Electrical"]), fld("priority", "Priority", "radio", ["Routine", "Urgent", "Emergency"]), fld("notes", "Triage notes", "text")], "In the native tenant triage app, triage {request_id}, reported {reported_date}, category {category}, priority {priority}. Notes: {notes}", {"request_id": ["TR-1042", "TR-1188", "TR-1290"], "notes": ["Tenant contact uses synthetic example data.", "Access window confirmed.", "Vendor dispatch recommended."]}),
    "native_unit_closeout": native_entry("Native Unit Closeout", "Close inspection", [fld("unit_id", "Unit ID", "text"), fld("inspection_date", "Inspection date", "text"), fld("result", "Result", "radio", ["Pass", "Punch", "Fail"]), fld("photos_verified", "Photos verified", "checkbox"), fld("notes", "Closeout notes", "text")], "In the native unit closeout app, close {unit_id}, inspection {inspection_date}, result {result}. Mark photos verified. Notes: {notes}", {"unit_id": ["Unit 204", "Unit 311", "Unit B-18"], "notes": ["Keys returned.", "Cleaning pass verified.", "Punch items assigned."]}),
    "native_production_release": native_entry("Native Production Release", "Release order", [fld("order_id", "Order ID", "text"), fld("release_date", "Release date", "text"), fld("quantity", "Quantity", "text"), fld("priority", "Priority", "radio", ["Normal", "Expedite", "Hot lot"]), fld("materials_verified", "Materials verified", "checkbox"), fld("notes", "Release notes", "text")], "In the native production release app, release order {order_id} on {release_date}, quantity {quantity}, priority {priority}. Mark materials verified. Notes: {notes}", {"order_id": ["PO-M-1042", "PO-M-1188", "PO-M-1290"], "notes": ["First article check required.", "Traveler revision verified.", "Line clearance complete."]}),
    "native_nonconformance_disposition": native_entry("Native NCR Disposition", "Save disposition", [fld("ncr_id", "NCR ID", "text"), fld("disposition_date", "Disposition date", "text"), fld("part", "Part", "text"), fld("decision", "Decision", "radio", ["Rework", "Use as is", "Scrap"]), fld("notes", "Disposition notes", "text")], "In the native nonconformance app, disposition {ncr_id} on {disposition_date}, part {part}, decision {decision}. Notes: {notes}", {"ncr_id": ["NCR-104", "NCR-118", "NCR-131"], "part": ["bracket B-42", "housing H-18", "shaft S-07"], "notes": ["Rework router attached.", "Engineering rationale documented.", "Scrap approval recorded."]}),
    "native_downtime_report": native_entry("Native Downtime Report", "Submit downtime", [fld("machine_id", "Machine ID", "text"), fld("downtime_date", "Downtime date", "text"), fld("minutes", "Minutes", "text"), fld("cause", "Cause", "radio", ["Mechanical", "Electrical", "Material"]), fld("notes", "Downtime notes", "text")], "In the native downtime app, report machine {machine_id} on {downtime_date}, {minutes} minutes, cause {cause}. Notes: {notes}", {"machine_id": ["MCH-104", "MCH-118", "MCH-131"], "notes": ["Restart verification completed.", "Operator waited for material.", "Maintenance reset sensor."]}),
    "native_outage_dispatch": native_entry("Native Outage Dispatch", "Dispatch crew", [fld("outage_id", "Outage ID", "text"), fld("dispatch_date", "Dispatch date", "text"), fld("crew", "Crew", "radio", ["Crew A", "Crew B", "Crew C"]), fld("priority", "Priority", "radio", ["Routine", "Urgent", "Emergency"]), fld("notes", "Dispatch notes", "text")], "In the native outage dispatch app, dispatch outage {outage_id} on {dispatch_date}, {crew}, priority {priority}. Notes: {notes}", {"outage_id": ["OUT-1042", "OUT-1188", "OUT-1290"], "notes": ["Public safety hazard reported.", "Access gate code in packet.", "Crew acknowledgment confirmed."]}),
    "native_meter_exception": native_entry("Native Meter Exception", "Resolve exception", [fld("meter_id", "Meter ID", "text"), fld("inspection_date", "Inspection date", "text"), fld("exception_type", "Exception type", "radio", ["Access blocked", "Meter damaged", "Read mismatch"]), fld("action", "Action", "radio", ["Reschedule", "Replace", "Escalate"]), fld("notes", "Exception notes", "text")], "In the native meter exception app, resolve meter {meter_id} on {inspection_date}, type {exception_type}, action {action}. Notes: {notes}", {"meter_id": ["MTR-1042", "MTR-1188", "MTR-1290"], "notes": ["Photo evidence attached.", "Access instructions updated.", "No customer identity included."]}),
    "native_matter_intake": native_entry("Native Matter Intake", "Open matter", [fld("matter_id", "Matter ID", "text"), fld("opened_date", "Opened date", "text"), fld("matter_type", "Matter type", "radio", ["Contract", "Employment", "Regulatory"]), fld("risk", "Risk", "radio", ["Low", "Moderate", "High"]), fld("notes", "Matter notes", "text")], "In the native legal matter app, open {matter_id} on {opened_date}, type {matter_type}, risk {risk}. Notes: {notes}", {"matter_id": ["MAT-1042", "MAT-1188", "MAT-1290"], "notes": ["Synthetic business facts only.", "Conflict check pending.", "Responsible attorney assigned."]}),
}


def expansion_native_entry(title, submit, noun, prefix, decision_label, options, checkbox_label, extra=None):
    fields = [
        fld("record_id", "Record ID", "text"),
        fld("review_date", "Review date", "text"),
        fld("assignee", "Assignee", "text"),
    ]
    extra_sentence = ""
    if extra:
        ekey, elabel, etype, *rest = extra
        fields.append(fld(ekey, elabel, etype, rest[0] if rest else None))
        verb = "Set" if etype == "radio" else "Enter"
        extra_sentence = f" {verb} {elabel.lower()} to {{{ekey}}}." if etype == "radio" else f" {verb} {elabel.lower()} as {{{ekey}}}."
    fields.extend([
        fld("decision", decision_label, "radio", options),
        fld("verified", checkbox_label, "checkbox"),
        fld("notes", "Notes", "text"),
    ])
    instruction = ("In the native " + noun + " workflow, process record {record_id} dated {review_date} for assignee {assignee}." +
                   extra_sentence + " Set " + decision_label.lower() + " to {decision}; mark " + checkbox_label.lower() + ". Notes: {notes}")
    return native_entry(title, submit, fields, instruction, {"record_id": [prefix + "-104", prefix + "-118", prefix + "-131"], "notes": ["Synthetic record only.", "Supervisor review completed.", "Evidence attachment verified.", "Follow-up owner assigned."]})


EXPANSION_WORKFLOWS = [
    ("native_server_patch_window", "Native Server Patch Window", "Approve patch window", "server patch", "SP", "Patch decision", ["Approve", "Hold", "Rollback"], "Rollback verified", ("system", "Target system", "text")),
    ("native_backup_restore_test", "Native Backup Restore Test", "Record restore test", "backup restore", "BR", "Restore result", ["Pass", "Partial", "Fail"], "Evidence attached", ("system", "Backup system", "text")),
    ("native_access_deprovisioning", "Native Access Deprovisioning", "Complete deprovisioning", "access deprovisioning", "AD", "Completion state", ["Complete", "Exception", "Escalate"], "Accounts verified", ("system", "System", "text")),
    ("native_security_incident_triage", "Native Security Incident Triage", "Save triage", "security incident triage", "SI", "Triage severity", ["Low", "High", "Critical"], "Containment started", ("system", "Affected system", "text")),
    ("native_network_change_review", "Native Network Change Review", "Approve network change", "network change", "NC", "Change decision", ["Approve", "Conditional", "Reject"], "Backout verified", ("system", "Network segment", "text")),
    ("native_certificate_renewal", "Native Certificate Renewal", "Record renewal", "certificate renewal", "CR", "Renewal state", ["Renewed", "Pending", "Expired"], "Chain verified", ("system", "Service name", "text")),
    ("native_cloud_cost_exception", "Native Cloud Cost Exception", "Resolve cost exception", "cloud cost exception", "CC", "Cost decision", ["Approve", "Rightsize", "Escalate"], "Budget owner notified", ("amount", "Exception amount", "text")),
    ("native_backup_failure_escalation", "Native Backup Failure Escalation", "Escalate failure", "backup failure", "BF", "Escalation level", ["Operational", "Urgent", "Critical"], "Retry completed", ("system", "Backup job", "text")),
    ("native_vulnerability_exception", "Native Vulnerability Exception", "Record exception", "vulnerability exception", "VX", "Exception decision", ["Approve", "Mitigate", "Reject"], "Compensating control verified", ("system", "Affected asset", "text")),
    ("native_release_approval", "Native Release Approval", "Approve release", "release approval", "RA", "Release decision", ["Approve", "Hold", "Reject"], "Rollback plan verified", ("system", "Release train", "text")),
    ("native_water_main_shutdown", "Native Water Main Shutdown", "Approve shutdown", "water main shutdown", "WM", "Shutdown decision", ["Approve", "Conditional", "Cancel"], "Customers notified", ("location", "Shutdown location", "text")),
    ("native_traffic_signal_repair", "Native Traffic Signal Repair", "Close repair", "traffic signal repair", "TS", "Repair result", ["Complete", "Temporary", "Follow-up"], "Signal tested", ("location", "Intersection", "text")),
    ("native_streetlight_outage", "Native Streetlight Outage", "Close outage", "streetlight outage", "SL", "Outage result", ["Resolved", "Partial", "Escalate"], "Light verified", ("location", "Pole location", "text")),
    ("native_stormwater_inspection", "Native Stormwater Inspection", "Save inspection", "stormwater inspection", "SW", "Inspection result", ["Pass", "Maintenance", "Violation"], "Photos attached", ("location", "Structure location", "text")),
    ("native_bridge_inspection_review", "Native Bridge Inspection Review", "Record review", "bridge inspection", "BI", "Review decision", ["Routine", "Priority", "Critical"], "Load rating checked", ("location", "Bridge segment", "text")),
    ("native_utility_permit_release", "Native Utility Permit Release", "Release permit", "utility permit", "UP", "Release decision", ["Release", "Hold", "Reject"], "Fees verified", ("location", "Work location", "text")),
    ("native_meter_changeout", "Native Meter Changeout", "Record changeout", "meter changeout", "MC", "Changeout result", ["Complete", "Retest", "Failed"], "Reading verified", ("location", "Service address area", "text")),
    ("native_water_quality_sample", "Native Water Quality Sample", "Record sample", "water quality sample", "WQ", "Sample result", ["Pass", "Retest", "Exceedance"], "Chain sealed", ("location", "Sample station", "text")),
    ("native_sewer_overflow_response", "Native Sewer Overflow Response", "Close response", "sewer overflow response", "SO", "Response result", ["Contained", "Monitoring", "Escalated"], "Area cleaned", ("location", "Response location", "text")),
    ("native_pothole_repair_closeout", "Native Pothole Repair Closeout", "Close repair", "pothole repair", "PR", "Closeout result", ["Pass", "Corrective", "Fail"], "Photo verified", ("location", "Road segment", "text")),
    ("native_biomedical_device_pm", "Native Biomedical Device PM", "Record maintenance", "biomedical device maintenance", "BM", "Maintenance result", ["Pass", "Repair", "Remove"], "Safety tested", ("equipment", "Device", "text")),
    ("native_infection_control_round", "Native Infection Control Round", "Save round", "infection control round", "IC", "Round result", ["Pass", "Observe", "Escalate"], "Checklist complete", ("location", "Unit", "text")),
    ("native_blood_bank_temperature", "Native Blood Bank Temperature", "Record temperature check", "blood bank temperature check", "BB", "Temperature state", ["In range", "Excursion", "Failure"], "Alarm tested", ("equipment", "Storage unit", "text")),
    ("native_pharmacy_inventory_exception", "Native Pharmacy Inventory Exception", "Resolve exception", "pharmacy inventory exception", "PI", "Exception decision", ["Approve", "Recount", "Escalate"], "Second check complete", ("quantity", "Variance quantity", "text")),
    ("native_radiation_safety_audit", "Native Radiation Safety Audit", "Save audit", "radiation safety audit", "RS", "Audit result", ["Pass", "Corrective", "Violation"], "Dosimetry checked", ("location", "Audit area", "text")),
    ("native_invoice_variance_review", "Native Invoice Variance Review", "Resolve variance", "invoice variance", "IV", "Variance decision", ["Approve", "Dispute", "Escalate"], "Purchase order matched", ("amount", "Variance amount", "text")),
    ("native_vendor_master_change", "Native Vendor Master Change", "Approve vendor change", "vendor master change", "VM", "Change decision", ["Approve", "Hold", "Reject"], "Banking verified", ("vendor", "Vendor", "text")),
    ("native_expense_policy_exception", "Native Expense Policy Exception", "Resolve expense exception", "expense policy exception", "EP", "Exception decision", ["Approve", "Explain", "Reject"], "Receipt verified", ("amount", "Expense amount", "text")),
    ("native_capital_asset_disposal", "Native Capital Asset Disposal", "Approve disposal", "capital asset disposal", "CA", "Disposal decision", ["Approve", "Auction", "Hold"], "Asset tag verified", ("book_value", "Book value", "text")),
    ("native_procurement_bid_opening", "Native Procurement Bid Opening", "Record bid opening", "procurement bid opening", "PB", "Opening state", ["Complete", "Addendum", "Cancelled"], "Conflict check complete", ("vendor", "Low bidder", "text")),
    ("native_facility_use_permit", "Native Facility Use Permit", "Approve facility use", "facility use permit", "FU", "Permit decision", ["Approve", "Conditional", "Deny"], "Insurance verified", ("location", "Facility", "text")),
    ("native_transportation_route_change", "Native Transportation Route Change", "Approve route change", "transportation route change", "TR", "Route decision", ["Approve", "Trial", "Reject"], "Families notified", ("location", "Route area", "text")),
    ("native_special_education_service_log", "Native Special Education Service Log", "Save service log", "special education service log", "SE", "Log state", ["Complete", "Makeup", "Missed"], "Plan verified", None),
    ("native_curriculum_materials_inventory", "Native Curriculum Materials Inventory", "Save inventory", "curriculum materials inventory", "CM", "Inventory result", ["Complete", "Short", "Surplus"], "Barcode scan complete", ("location", "Storage location", "text")),
    ("native_school_repair_emergency", "Native School Repair Emergency", "Dispatch emergency repair", "school emergency repair", "ER", "Dispatch priority", ["Urgent", "Emergency", "Standby"], "Area isolated", ("location", "School area", "text")),
    ("native_production_line_changeover", "Native Production Line Changeover", "Approve changeover", "production line changeover", "PL", "Changeover decision", ["Approve", "Trial", "Hold"], "First article verified", ("equipment", "Line", "text")),
    ("native_machine_guarding_exception", "Native Machine Guarding Exception", "Resolve guarding exception", "machine guarding exception", "MG", "Exception decision", ["Correct", "Interim control", "Stop work"], "Area barricaded", ("equipment", "Machine", "text")),
    ("native_batch_record_review", "Native Batch Record Review", "Release batch record", "batch record review", "BR", "Release decision", ["Release", "Investigate", "Reject"], "Signatures verified", ("quantity", "Batch quantity", "text")),
    ("native_nonconformance_disposition", "Native Nonconformance Disposition", "Record disposition", "nonconformance disposition", "ND", "Disposition", ["Use as-is", "Rework", "Scrap"], "Engineering approved", ("quantity", "Affected quantity", "text")),
    ("native_calibration_due_review", "Native Calibration Due Review", "Schedule calibration", "calibration due review", "CD", "Calibration priority", ["Routine", "Due", "Overdue"], "Certificate verified", ("equipment", "Instrument", "text")),
]

try:
    from opscollect import DOMAIN_EXPANSION_ROWS
    for domain_slug, title, noun, prefix, decision_label, decision_options, checkbox_label, extra in DOMAIN_EXPANSION_ROWS:
        native_extra = (extra[0], extra[1], "radio", extra[3]) if extra[2] in ("select", "radio") and extra[3] else (extra[0], extra[1], "text")
        EXPANSION_WORKFLOWS.append(("native_" + domain_slug, "Native " + title, "Record " + noun, noun, prefix, decision_label, decision_options, checkbox_label, native_extra))
except Exception:
    pass

for key, title, submit, noun, prefix, decision_label, options, checkbox_label, extra in EXPANSION_WORKFLOWS:
    EXTRA_WORKFLOWS[key] = expansion_native_entry(title, submit, noun, prefix, decision_label, options, checkbox_label, extra)
WORKFLOWS.update(EXTRA_WORKFLOWS)


def generic_native_values(workflow, seed, rng, date, later):
    spec = WORKFLOWS[workflow]
    values = {}
    text_values = spec.get("text_values") or {}
    for f in spec["fields"]:
        key = f["key"]
        if f["type"] == "radio":
            opts = f["options"]
            values[key] = opts[(seed + len(key)) % len(opts)]
        elif f["type"] == "checkbox":
            values[key] = True
        else:
            choices = text_values.get(key)
            if choices:
                value = choices[(seed + len(key)) % len(choices)]
                if key.endswith(("_id", "_number")) or key in {"drawing", "document_number", "application_number", "po_number"}:
                    value = f"{value}-{seed % 100000:05d}"
                values[key] = value
            elif "date" in key:
                values[key] = later if any(part in key for part in ("due", "expires", "needed")) else date
            elif key in ("labor_hours", "quantity", "attendee_count", "duration_days", "percent_complete", "hours"):
                values[key] = str(4 + (seed * (len(key)+2)) % 80)
            elif key in ("material_cost", "equipment_cost", "book_value", "amount"):
                values[key] = str(400 + (seed * 17) % 24000)
            elif key == "quantity":
                values[key] = str(2 + (seed * 5) % 180)
            elif key == "employee":
                values[key] = choose(EMPLOYEES, seed, len(key))
            elif key in ("reviewer", "inspector", "investigator", "presenter", "responder", "assignee", "technician"):
                values[key] = choose(TECHS, seed, len(key))
            elif key == "vendor":
                values[key] = choose(VENDORS, seed, len(key))
            elif key == "location":
                values[key] = choose(LOCATIONS, seed, len(key))
            elif key == "cost_code":
                values[key] = choose(["01-120", "03-310", "05-540", "09-910"], seed, 2)
            else:
                values[key] = key.replace("_", " ") + " " + str(seed % 997)
    return values


def choose(seq, seed, offset=0):
    return seq[(seed + offset) % len(seq)]



def ensure_unique_instruction(instruction, workflow, seed):
    if re.search(r"-\d{4,}", instruction):
        return instruction
    prefix = "".join(part[0] for part in workflow.replace("native_", "").split("_") if part)[:5].upper() or "WRK"
    return instruction + f" Tracking reference {prefix}-{seed % 100000:05d}."

def generate_native_ops_task(workflow, seed, episode_id=None):
    rng = random.Random(seed + 77)
    spec_template = WORKFLOWS[workflow]
    episode_id = episode_id or f"nativeops-{workflow.replace('native_','').replace('_','')}-{seed:08x}"
    date = f"2026-{1 + seed % 12:02d}-{1 + (seed * 7) % 28:02d}"
    later = f"2026-{1 + (seed + 2) % 12:02d}-{1 + (seed * 5 + 4) % 28:02d}"
    if workflow == "native_maintenance_window":
        values = {"asset": choose(ASSETS, seed, 1), "technician": choose(TECHS, seed, 2), "date": date, "priority": ["Routine", "Urgent", "Critical"][(seed//3)%3], "access_note": rng.choice(["Coordinate roof access.", "Use lockout tagout.", "Security escort required."])}
        instruction = f"In the native maintenance planner, create a window for {values['asset']} on {date}. Assign {values['technician']}, set {values['priority'].lower()} priority, and enter the access note: {values['access_note']}"
    elif workflow == "native_inventory_adjustment":
        values = {"item": rng.choice(["copper fittings", "anchor bolts", "filter media", "junction boxes"]), "counted": str(5+(seed*7)%150), "reason": ["Miscount", "Damage", "Transfer"][(seed//4)%3], "note": rng.choice(["Count verified twice.", "Damaged units segregated.", "Transfer posted late."])}
        instruction = f"In the native inventory app, post an adjustment for {values['item']} with counted quantity {values['counted']}, reason {values['reason'].lower()}, and note: {values['note']}"
    elif workflow == "native_safety_permit":
        values = {"location": choose(LOCATIONS, seed, 2), "crew": choose(TECHS, seed, 3), "date": date, "risk": ["Low", "Medium", "High"][(seed//3)%3], "barricaded": True}
        instruction = f"In the native safety permit app, issue a {values['risk'].lower()}-risk permit for {values['location']} on {date}. Crew lead {values['crew']}; confirm the area is barricaded."
    elif workflow == "native_equipment_checkout":
        values = {"equipment": rng.choice(["rotary laser", "torque wrench", "core drill", "inspection camera"]), "borrower": choose(EMPLOYEES, seed, 1), "return_date": later, "condition": ["Good", "Worn", "Inspect"][(seed//4)%3], "accessories": True}
        instruction = f"In the native equipment checkout app, record checkout of the {values['equipment']} to {values['borrower']} returning {later}; condition {values['condition'].lower()} and accessories complete."
    elif workflow == "native_budget_transfer":
        values = {"from_account": choose(ACCOUNTS, seed, 1), "to_account": choose(ACCOUNTS, seed, 3), "amount": str(500+(seed*37)%45000), "effective_date": date, "justification": rng.choice(["Cover approved scope transfer.", "Align revised procurement plan.", "Move unused contingency."])}
        if values["to_account"] == values["from_account"]: values["to_account"] = choose(ACCOUNTS, seed, 4)
        instruction = f"In the native budget transfer app, approve ${values['amount']} from {values['from_account']} to {values['to_account']} effective {date}. Justification: {values['justification']}"
    elif workflow == "native_access_review":
        values = {"user": choose(EMPLOYEES, seed, 2), "system": rng.choice(["project controls", "document vault", "procurement portal"]), "review_date": date, "decision": ["Approve", "Modify", "Revoke"][(seed//3)%3], "notes": rng.choice(["Access matches assignment.", "Reduced after role change.", "Project access no longer needed."])}
        instruction = f"In the native access review app, record {values['decision'].lower()} for {values['user']} on {values['system']}, dated {date}. Note: {values['notes']}"
    elif workflow == "native_quality_checklist":
        values = {"area": choose(LOCATIONS, seed, 3), "inspector": choose(TECHS, seed, 1), "result": ["Pass", "Notes", "Fail"][(seed//5)%3], "measurements": True, "photos": True, "notes": rng.choice(["No open deficiencies.", "Sealant touch-up required.", "Fastener spacing correction needed."])}
        instruction = f"In the native quality checklist, inspect {values['area']} with inspector {values['inspector']}; check measurements and photos, result {values['result'].lower()}, note: {values['notes']}"
    elif workflow == "native_purchase_request":
        values = {"vendor": choose(VENDORS, seed, 2), "item": rng.choice(["fire-rated access panels", "pipe insulation", "LED retrofit kits", "high-efficiency filters"]), "quantity": str(2+(seed*3)%80), "account": choose(ACCOUNTS, seed, 4), "urgency": ["Standard", "Expedite", "Emergency"][(seed//5)%3], "needed": date}
        instruction = f"In the native purchase request app, request {values['quantity']} units of {values['item']} from {values['vendor']}. Charge {values['account']}, urgency {values['urgency'].lower()}, needed {date}."
    elif workflow in EXTRA_WORKFLOWS:
        values = generic_native_values(workflow, seed, rng, date, later)
        instruction = spec_template.get("instruction_template", "").format(**values)
    else:
        raise ValueError(workflow)
    fields = []
    text_keys = [f["key"] for f in spec_template["fields"] if f["type"] == "text"]
    correction_key = text_keys[seed % len(text_keys)] if text_keys and seed % 3 == 0 else None
    for f in spec_template["fields"]:
        item = dict(f)
        desired = values.get(f["key"])
        if f["type"] == "radio":
            wrong = next((x for x in f["options"] if x != desired), f["options"][0])
            item["initial"] = wrong
        elif f["type"] == "checkbox":
            item["initial_bool"] = not bool(desired)
        else:
            item["initial"] = "WRONG-" + str(seed % 1000) if f["key"] == correction_key else ""
        fields.append(item)
    # Per-episode field-order shuffle breaks positional shortcuts: layout and fill
    # order both follow this shuffled spec, while actions stay control-key addressed.
    rng.shuffle(fields)
    return {"schema_version": "task.native_ops.v1", "episode_id": episode_id, "seed": seed, "workflow": workflow, "family": workflow, "primary_origin": "native_mac", "instruction": ensure_unique_instruction(instruction, workflow, seed), "title": spec_template["title"], "submit_label": spec_template["submit"], "fields": fields, "values": values, "leakage_group": f"{workflow}-seedgroup-{seed % 31}", "split_group": f"{workflow}-seed-{seed % 31}"}


def ax_eval(expr, timeout=5, proc="NativeOps"):
    return require_osascript('tell application "System Events" to tell process "' + proc + '" to get ' + expr, timeout=timeout).strip()


def ax_exists(expr, proc="NativeOps"):
    try:
        return ax_eval("exists " + expr, proc=proc) == "true"
    except Exception:
        return False


def ax_click(expr, proc="NativeOps"):
    require_osascript('tell application "System Events" to tell process "' + proc + '" to click ' + expr, timeout=5)


def ax_focus(expr, proc="NativeOps"):
    require_osascript('tell application "System Events" to tell process "' + proc + '" to set focused of ' + expr + ' to true', timeout=5)


def ax_type(text):
    require_osascript('tell application "System Events" to keystroke ' + json.dumps(text), timeout=8)


def ax_set_value(proc, expr, text):
    script = ('tell application "System Events"\ntell process "' + proc + '"\n'
              'set focused of ' + expr + ' to true\n'
              'set value of ' + expr + ' to ' + json.dumps(text) + '\nend tell\nend tell')
    require_osascript(script, timeout=8)


def post_hardware_key(keycode):
    import Quartz
    for down in (True, False):
        event = Quartz.CGEventCreateKeyboardEvent(None, keycode, down)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)
        time.sleep(0.025)


def physical_click_expr(expr):
    pos = parse_pair(ax_eval("position of " + expr))
    size = parse_pair(ax_eval("size of " + expr))
    if not pos or not size:
        raise RuntimeError("cannot resolve click geometry")
    import Quartz
    point = Quartz.CGPointMake(pos[0] + size[0] / 2.0, pos[1] + size[1] / 2.0)
    for event_type in (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp):
        event = Quartz.CGEventCreateMouseEvent(None, event_type, point, Quartz.kCGMouseButtonLeft)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)
        time.sleep(0.035)




def parse_pair(text):
    try:
        a, b = [float(x.strip()) for x in text.split(",")[:2]]
        return a, b
    except Exception:
        return None


def control_exprs(task, proc="NativeOps"):
    mapping = {}
    text_index = 1
    radio_index = 1
    checkbox_index = 1
    for f in task["fields"]:
        if f["type"] == "text":
            mapping[f["key"]] = (f"text field {text_index} of window 1", "text field", f["label"])
            text_index += 1
        elif f["type"] == "radio":
            for opt in f["options"]:
                key = f["key"] + "-" + slug(opt)
                mapping[key] = (f"radio button {radio_index} of window 1", "radio button", opt)
                radio_index += 1
        elif f["type"] == "checkbox":
            mapping[f["key"]] = (f"checkbox {checkbox_index} of window 1", "checkbox", f["label"])
            checkbox_index += 1
    mapping["validate-button"] = (f'button "Validate entries" of window 1', "button", "Validate entries")
    mapping["submit-button"] = (f'button "{task["submit_label"]}" of window 1', "button", task["submit_label"])
    if ax_exists('window "Confirm native submission"', proc=proc):
        mapping["confirm-button"] = ('button "Confirm submission" of window "Confirm native submission"', "button", "Confirm submission")
    return mapping


def control_box(expr, obs, cache_key, proc="NativeOps"):
    cache_key = (proc,) + tuple(cache_key) if isinstance(cache_key, tuple) else (proc, cache_key)
    pair = GLOBAL_CONTROL_CACHE.get(cache_key)
    if pair is None:
        pos = parse_pair(ax_eval("position of " + expr, proc=proc))
        size = parse_pair(ax_eval("size of " + expr, proc=proc))
        pair = (pos, size)
        if pos and size:
            GLOBAL_CONTROL_CACHE[cache_key] = pair
    else:
        pos, size = pair
    if not pos or not size:
        return None
    sw, sh = obs.get("source_size_px") or obs["size_px"]
    ow, oh = obs["size_px"]
    sx, sy = ow / sw, oh / sh
    crop = obs.get("capture_window_bounds") or [0.0, 0.0, 0.0, 0.0]
    left, top = (pos[0] - crop[0]) * sx, (pos[1] - crop[1]) * sy
    width, height = size[0] * sx, size[1] * sy
    return [round(left, 3), round(top, 3), round(left + width, 3), round(top + height, 3)]


def native_ops_controls(obs, task, proc="NativeOps"):
    controls = []
    for key, (expr, role, label) in control_exprs(task, proc=proc).items():
        try:
            box = control_box(expr, obs, (task["workflow"], expr), proc=proc)
        except Exception:
            box = None
        if box:
            controls.append({"key": key, "ref": "no" + stable_hash(key)[:5], "role": role, "label": label, "box": box, "ax": expr})
    return controls


def read_state(state_dir):
    path = state_dir / "state.json"
    if not path.exists():
        return {"values": {}, "focused": "", "confirm_open": False}
    try:
        return json.loads(path.read_text())
    except Exception:
        return {"values": {}, "focused": "", "confirm_open": False}


def read_events(state_dir):
    path = state_dir / "events.jsonl"
    if not path.exists():
        return []
    out = []
    for line in path.read_text().splitlines():
        try: out.append(json.loads(line))
        except Exception: pass
    return out


def read_submission(state_dir):
    path = state_dir / "submission.json"
    if not path.exists():
        return None
    try: return json.loads(path.read_text())
    except Exception: return None


def planned_native_ops_actions(task):
    actions = []
    first_text = True
    for f in task["fields"]:
        desired = task["values"][f["key"]]
        if f["type"] == "text":
            if first_text:
                first_text = False
            else:
                actions.append({"op": "press_key", "key": "tab", "control": f["key"], "field": f["key"]})
            op = "replace_text" if f.get("initial") else "type"
            actions.append({"op": op, "control": f["key"], "field": f["key"], "text": str(desired)})
        elif f["type"] == "radio":
            actions.append({"op": "click", "control": f["key"] + "-" + slug(desired), "field": f["key"], "value": desired})
        elif f["type"] == "checkbox":
            actions.append({"op": "click", "control": f["key"], "field": f["key"], "value": desired})
    actions.extend([{"op": "click", "control": "validate-button"}, {"op": "click", "control": "submit-button"}, {"op": "click", "control": "confirm-button"}, {"op": "report_result", "result": "submitted"}])
    return actions


def verify_native_ops(task, action, state, events, submission, focused_key=None):
    expected = observed = None; ok = False
    values = state.get("values") or {}
    if action["op"] == "press_key" and action.get("key") == "tab":
        key = action["field"]; expected = {"focused": key}; observed = {"focused": state.get("focused") or focused_key}; ok = observed == expected
    elif action.get("field") and action["op"] == "click" and action["control"] == action.get("field") and not action.get("value"):
        key = action["field"]; expected = {"focused": key}; observed = {"focused": state.get("focused")}; ok = observed == expected
    elif action.get("field") and action["op"] in ("type", "replace_text"):
        key = action["field"]; expected = {key: action["text"]}; observed = {key: values.get(key)}; ok = observed == expected
    elif action.get("field"):
        key = action["field"]; expected = {key: action.get("value")}; observed = {key: values.get(key)}; ok = observed == expected
    elif action.get("control") == "validate-button":
        validates = [e for e in events if e.get("kind") == "validate"]
        expected = {"valid": True}; observed = {"valid": validates[-1].get("valid") if validates else None}; ok = observed == expected
    elif action.get("control") == "submit-button":
        expected = {"confirm_open": True}; observed = {"confirm_open": state.get("confirm_open")}; ok = observed == expected
    elif action.get("control") == "confirm-button":
        expected = {"submitted": True, "values": task["values"]}; observed = {"submission": submission}; ok = bool(submission) and submission.get("values") == task["values"]
    elif action["op"] == "report_result":
        expected = {"values": task["values"]}; observed = {"values": (submission or {}).get("values")}; ok = observed == expected
    return {"check": "native_ops_state_v1", "expected": expected, "observed": observed, "step_verified": bool(ok), "invariants": {"fixture_process": True}}


def cleanup_nativeops_processes(except_pid=None, proc_name="NativeOps"):
    try:
        binary = str(APP_BINARY if proc_name == "NativeOps" else APP_BINARY.parent / proc_name)
        proc = subprocess.run(["pgrep", "-f", binary + " --spec"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5)
        for token in proc.stdout.decode().split():
            pid = int(token)
            if except_pid and pid == except_pid:
                continue
            try:
                os.kill(pid, 15)
            except ProcessLookupError:
                pass
    except Exception:
        pass


def collect_native_ops_episode(workflow, seed, episode_id=None, proc_name="NativeOps"):
    binary = ensure_ops_binary()
    task = generate_native_ops_task(workflow, seed, episode_id)
    episode_id = task["episode_id"]
    episode_dir = DATA_ROOT / "episodes" / workflow / episode_id
    state_dir = PROJECT_ROOT / "state" / "native_ops" / episode_id
    episode_dir.mkdir(parents=True, exist_ok=True)
    (episode_dir / "observations").mkdir(exist_ok=True)
    if state_dir.exists():
        import shutil; shutil.rmtree(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    spec = {"title": task["title"] + " — " + episode_id[-8:], "episode": episode_id, "state_dir": str(state_dir), "submit_label": task["submit_label"], "validate_label": "Validate entries", "fields": task["fields"]}
    spec_path = state_dir / "fixture-spec.json"
    write_json_atomic(spec_path, spec)
    started = utc_now(); decisions = []; timings = {"actions": []}; error = None; final_ok = False; proc = None
    try:
        cleanup_nativeops_processes(proc_name=proc_name)
        time.sleep(0.1)
        run_binary = binary if proc_name == "NativeOps" else (APP_BINARY.parent / proc_name)
        proc = subprocess.Popen([str(run_binary), "--spec", str(spec_path), "--no-activate"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        deadline = time.time() + 8
        while time.time() < deadline and not (state_dir / "state.json").exists():
            time.sleep(0.15)
        if proc_name == "NativeOps":
            try:
                require_osascript('tell application "System Events" to tell process "' + proc_name + '" to set frontmost to true', timeout=5)
            except Exception:
                pass
        # Parallel lanes never raise windows: AX dispatch and window-filter
        # capture are focus-independent, and avoiding frontmost keeps global
        # keyboard focus stable for any co-running keystroke-based collector.
        win_deadline = time.time() + 6
        while time.time() < win_deadline and not ax_exists("window 1", proc=proc_name):
            time.sleep(0.2)
        planned = planned_native_ops_actions(task)
        if proc_name != "NativeOps":
            # Parallel lanes cannot hold key-window focus, so keyboard-tab
            # navigation is impossible to perform truthfully; direct control
            # targeting keeps every action process-local and verifiable.
            planned = [a for a in planned if not (a["op"] == "press_key" and a.get("key") == "tab")]
        recent = []
        outcomes = []
        cached_controls = None
        for step, action in enumerate(planned, 1):
            obs = capture_screen(episode_dir, episode_id, step, window_owner=proc_name, ax_owner=proc_name)
            if cached_controls is None:
                cached_controls = native_ops_controls(obs, task, proc=proc_name)
            obs["controls"] = [dict(c) for c in cached_controls] + [dict(c) for c in obs.get("ax_controls", [])]
            write_json_atomic(episode_dir / "observations" / f"{obs['frame_id']}.json", obs)
            control_map = {c["key"]: c for c in obs["controls"]}
            if action.get("control") and action["control"] not in control_map:
                retry_deadline = time.time() + 4
                while action["control"] not in control_map and time.time() < retry_deadline:
                    time.sleep(0.3)
                    cached_controls = native_ops_controls(obs, task, proc=proc_name)
                    obs["controls"] = [dict(c) for c in cached_controls]
                    control_map = {c["key"]: c for c in obs["controls"]}
                write_json_atomic(episode_dir / "observations" / f"{obs['frame_id']}.json", obs)
                if action["control"] not in control_map:
                    raise RuntimeError(f"missing control {action['control']}")
            dispatch_start = monotonic_ms()
            if action["op"] == "press_key" and action.get("key") == "tab":
                ax_focus(control_map[action["control"]]["ax"], proc=proc_name)
            elif action.get("control"):
                if action["op"] in ("type", "replace_text"):
                    ax_set_value(proc_name, control_map[action["control"]]["ax"], action["text"])
                else:
                    ax_click(control_map[action["control"]]["ax"], proc=proc_name)
            if action["op"] == "type" and not action.get("control"):
                if proc_name != "NativeOps":
                    raise RuntimeError("control-less typing is not parallel-safe")
                ax_type(action["text"])
            time.sleep(0.05)
            dispatch_ms = monotonic_ms() - dispatch_start
            state = read_state(state_dir); events = read_events(state_dir); submission = read_submission(state_dir)
            def current_focused_key():
                return None
            check = verify_native_ops(task, action, state, events, submission, focused_key=current_focused_key())
            for _ in range(18):
                if check["step_verified"]:
                    break
                time.sleep(0.04)
                state = read_state(state_dir); events = read_events(state_dir); submission = read_submission(state_dir)
                check = verify_native_ops(task, action, state, events, submission, focused_key=current_focused_key())
            target = dict(action)
            if action.get("control"):
                target["ref"] = control_map[action["control"]]["ref"]
                target["control_key"] = action["control"]
            target.pop("control", None); target.pop("field", None)
            rec = {
                "schema_version": "slipstream.decision.v1", "decision_id": f"{episode_id}-d{step:02d}", "episode_id": episode_id, "step": step,
                "input": {"goal": task["instruction"], "recent": recent[-4:], "observation": obs, "execution_feedback": execution_feedback(outcomes)},
                "target": target,
                "provenance": {"source_id": "generated:native_ops_fixture", "source_revision": "native_ops.v2", "primary_origin": "native_mac", "actor": "scripted_expert", "synthetic": True, "human_demonstration": False, "permission": "original_generated_fixture"},
                "task": {"family": task["family"], "workflow": workflow, "seed": seed, "leakage_group": task["leakage_group"], "split_group": task["split_group"], "instruction_revision": 1, "coverage": {"app_family": "native_operations_app", "skill": workflow, "difficulty": 3, "modality": "native_gui", "loading_behavior": "modal_confirmation", "correction_type": "incorrect_initial_control_state", "language": "en"}},
                "audit_only": {"pre_frame": obs["frame_id"], "post_frame": None, "check": check["check"], "expected": check["expected"], "observed": check["observed"], "invariants": check["invariants"], "step_verified": check["step_verified"], "episode_verified": None, "grade": "A" if check["step_verified"] else "C", "timings": {"dispatch_ms": dispatch_ms}, "submission_sha256": sha256_bytes(json.dumps(submission, sort_keys=True).encode()) if submission else None},
                "dedup": {"key": stable_hash({"family": task["family"], "goal": task["instruction"], "frame": obs["image_sha256"], "target": target, "step": step})},
            }
            decisions.append(rec)
            outcomes.append(step_outcome(step, target, check["step_verified"], dispatch_ms=dispatch_ms))
            recent.append({k: v for k, v in target.items() if k in ("op", "ref", "value", "text", "key", "result")})
            timings["actions"].append({"step": step, "op": action["op"], "dispatch_ms": dispatch_ms})
            if not check["step_verified"]: break
        final_ok = len(decisions) == len(planned) and all(d["audit_only"]["step_verified"] for d in decisions)
        for i, rec in enumerate(decisions):
            rec["audit_only"]["post_frame"] = decisions[i + 1]["input"]["observation"]["frame_id"] if i + 1 < len(decisions) else rec["input"]["observation"]["frame_id"]
            rec["audit_only"]["episode_verified"] = final_ok
            if not final_ok: rec["audit_only"]["grade"] = "C"
    except Exception as exc:
        error = "".join(traceback.format_exception_only(type(exc), exc)).strip()
    finally:
        if proc and proc.poll() is None:
            proc.terminate()
            try: proc.wait(timeout=2)
            except Exception: proc.kill()
    if decisions and not final_ok:
        for rec in decisions:
            rec["audit_only"]["episode_verified"] = False
            rec["audit_only"]["grade"] = "C"
    if decisions:
        write_bytes_atomic(episode_dir / "decisions.jsonl", "".join(json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n" for row in decisions).encode())
    summary = {"schema_version": "slipstream.episode.v1", "episode_id": episode_id, "task": {"family": task["family"], "workflow": workflow, "seed": seed, "instruction": task["instruction"], "leakage_group": task["leakage_group"], "split_group": task["split_group"]}, "actor": "scripted_expert", "start": started, "end": utc_now(), "termination_reason": "complete" if final_ok else ("error" if error else "verification_failed"), "final_verdict": "pass" if final_ok else "fail", "error": error, "decision_count": len(decisions), "accepted_decision_count": len(decisions) if final_ok else 0, "grade_counts": {"A": len(decisions) if final_ok else 0, "C": 0 if final_ok else len(decisions)}, "timings": timings}
    write_json_atomic(episode_dir / "episode.json", summary)
    return {"episode_id": episode_id, "ok": final_ok, "decisions": len(decisions) if final_ok else 0, "error": error, "path": str(episode_dir.relative_to(PROJECT_ROOT))}


LANES = ["A", "B", "C", "D", "E"]


def _lane_episode(args):
    workflow, seed, lane = args
    proc_name = lane_proc_name(lane)
    try:
        return collect_native_ops_episode(workflow, seed, proc_name=proc_name)
    except Exception as exc:
        return {"episode_id": f"nativeops-{workflow}-{seed:08x}", "ok": False, "decisions": 0, "error": str(exc)}


def collect_native_ops_batch(workflow, episodes=3, start_seed=500000, workers=3):
    ensure_ops_binary()
    jobs = [(workflow, start_seed + i * 47, LANES[i % min(workers, len(LANES))]) for i in range(episodes)]
    if workers and workers > 1 and episodes > 1:
        import threading
        lanes = min(workers, len(LANES))
        lane_queues = [[] for _ in range(lanes)]
        for index, job in enumerate(jobs):
            lane_queues[index % lanes].append((index, job))
        results_by_index = {}

        def run_lane(queue):
            for index, job in queue:
                results_by_index[index] = _lane_episode((job[0], job[1], LANES[index % lanes]))

        threads = [threading.Thread(target=run_lane, args=(q,)) for q in lane_queues if q]
        for t in threads: t.start()
        for t in threads: t.join()
        results = [results_by_index[i] for i in range(len(jobs))]
    else:
        results = [_lane_episode(j) for j in jobs]
    return {"workflow": workflow, "episodes": len(results), "ok_episodes": sum(1 for r in results if r.get("ok")), "accepted_decisions": sum(int(r.get("decisions", 0)) for r in results if r.get("ok")), "workers": workers, "results": results}
