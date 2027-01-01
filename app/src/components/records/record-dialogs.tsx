"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { NativeSelect } from "@/components/ui/native-select";
import {
  createNote,
  createRecord,
  createTask,
  linkCompany,
  updateRecord,
  type CompanyRecord,
  type Organization,
  type PersonRecord,
  type RecordAt,
  type RecordFields,
  type RecordKind,
  type RecordsQuery,
} from "@/lib/records/api";
import { CompanyPicker, type PickedCompany } from "./company-picker";
import { RecordForm, type FieldSpec, type FormValues } from "./record-form";

const PERSON_FIELDS: FieldSpec[] = [
  { name: "firstName", label: "First name", required: "Enter a first name." },
  { name: "lastName", label: "Last name" },
  { name: "email", label: "Email", type: "email" },
  { name: "phone", label: "Phone", type: "tel" },
];
const PERSON_EDIT_FIELDS: FieldSpec[] = [
  ...PERSON_FIELDS,
  { name: "jobTitle", label: "Job title" },
  { name: "city", label: "City" },
  { name: "linkedinUrl", label: "LinkedIn" },
  { name: "doNotContact", label: "Do not contact this person", type: "checkbox" },
];
const COMPANY_FIELDS: FieldSpec[] = [
  { name: "name", label: "Name", required: "Enter a company name." },
  { name: "domainName", label: "Website" },
  { name: "address", label: "Street address" },
  { name: "employees", label: "Employees", type: "number" },
];
const COMPANY_EDIT_FIELDS: FieldSpec[] = [...COMPANY_FIELDS, { name: "linkedinUrl", label: "LinkedIn" }];

const blank = (fields: FieldSpec[]): FormValues => Object.fromEntries(fields.map((f) => [f.name, ""]));

const personValues = (r: PersonRecord | CompanyRecord): FormValues => {
  const p = r as PersonRecord;
  return {
    firstName: p.name.firstName,
    lastName: p.name.lastName,
    email: p.emails.primaryEmail,
    phone: p.phones.primaryPhoneNumber,
    jobTitle: p.jobTitle,
    city: p.city,
    linkedinUrl: p.linkedinUrl,
    doNotContact: p.doNotContact,
  };
};
const companyValues = (r: PersonRecord | CompanyRecord): FormValues => {
  const c = r as CompanyRecord;
  return {
    name: c.name,
    domainName: c.domainName,
    address: c.address,
    employees: c.employees === null ? "" : String(c.employees),
    linkedinUrl: c.linkedinUrl,
  };
};

/** Trimmed text; the employee count as a number, or "" to clear it. */
function toFields(values: FormValues, keepEmpty: boolean): RecordFields {
  const out: RecordFields = {};
  for (const [name, value] of Object.entries(values)) {
    const v = typeof value === "string" ? value.trim() : value;
    if (v === "" && !keepEmpty) continue;
    out[name] = name === "employees" && v !== "" ? Number(v) : v;
  }
  return out;
}

export function AddRecordDialog({
  kind,
  organizations,
  onSaved,
  onClose,
}: {
  kind: RecordKind;
  /** The one acted in first. With more than one, the person may pick another. */
  organizations: Organization[];
  /** `org` is set when the record was added to another organization than the one acted in. */
  onSaved: (id: string, org?: string) => void;
  onClose: () => void;
}) {
  const [org, setOrg] = useState("");
  const fields = kind === "people" ? PERSON_FIELDS : COMPANY_FIELDS;
  const label = kind === "people" ? "Add person" : "Add company";
  return (
    <RecordForm
      title={label}
      submitLabel={label}
      fields={fields}
      initial={blank(fields)}
      save={(values) => createRecord(kind, toFields(values, false), org || undefined)}
      onSaved={(id) => onSaved(id, org || undefined)}
      onClose={onClose}
    >
      {organizations.length > 1 && (
        <label className="block space-y-1 text-sm">
          <span className="block">Organization that keeps this record</span>
          <NativeSelect wrapperClassName="flex w-full" className="w-full" value={org} onChange={(e) => setOrg(e.target.value)}>
            {organizations.map((o, i) => (
              <option key={o.id} value={i ? o.id : ""}>
                {o.name}
              </option>
            ))}
          </NativeSelect>
        </label>
      )}
    </RecordForm>
  );
}

export function EditRecordDialog({
  at,
  record,
  onSaved,
  onClose,
}: {
  at: RecordAt;
  record: PersonRecord | CompanyRecord;
  onSaved: () => void;
  onClose: () => void;
}) {
  const person = at.type === "person";
  const valuesOf = person ? personValues : companyValues;
  return (
    <RecordForm
      title={person ? "Edit person" : "Edit company"}
      submitLabel="Save"
      fields={person ? PERSON_EDIT_FIELDS : COMPANY_EDIT_FIELDS}
      initial={valuesOf(record)}
      expected={record.updatedAt}
      valuesOf={valuesOf}
      save={(values, expected) => updateRecord(at, toFields(values, true), expected)}
      onSaved={onSaved}
      onClose={onClose}
    />
  );
}

type Target = RecordAt & { name: string };
const link = (t: Target): RecordFields => (t.type === "person" ? { personId: t.id } : { companyId: t.id });

export function AddTaskDialog({ target, onSaved, onClose }: { target: Target; onSaved: () => void; onClose: () => void }) {
  const fields: FieldSpec[] = [
    { name: "title", label: "Title", required: "Say what needs doing." },
    { name: "body", label: "Details", type: "textarea" },
    { name: "dueAt", label: "Due", type: "date" },
  ];
  return (
    <RecordForm
      title="Add task"
      description={`About ${target.name}`}
      submitLabel="Add task"
      fields={fields}
      initial={blank(fields)}
      save={(values) => createTask({ ...toFields(values, false), ...link(target) }, target.org)}
      onSaved={onSaved}
      onClose={onClose}
    />
  );
}

export function AddNoteDialog({ target, onSaved, onClose }: { target: Target; onSaved: () => void; onClose: () => void }) {
  const fields: FieldSpec[] = [
    { name: "title", label: "Title", required: "Give the note a title." },
    { name: "body", label: "Note", type: "textarea" },
  ];
  return (
    <RecordForm
      title="Add note"
      description={`About ${target.name}`}
      submitLabel="Add note"
      fields={fields}
      initial={blank(fields)}
      save={(values) => createNote({ ...toFields(values, false), ...link(target) }, target.org)}
      onSaved={onSaved}
      onClose={onClose}
    />
  );
}

export function LinkCompanyDialog({ target, onSaved, onClose }: { target: Target; onSaved: () => void; onClose: () => void }) {
  const [company, setCompany] = useState<PickedCompany | null>(null);
  const fields: FieldSpec[] = company
    ? [{ name: "role", label: "Role at the company", required: "Enter a role, such as owner or member." }]
    : [];
  return (
    <RecordForm
      title="Link to a company"
      description={target.name}
      submitLabel="Link"
      fields={fields}
      initial={{ role: "" }}
      ready={company !== null}
      save={(values) => linkCompany(target, company!.id, String(values.role).trim())}
      onSaved={onSaved}
      onClose={onClose}
    >
      {company ? (
        <p className="flex items-center justify-between gap-2 text-sm">
          <span className="min-w-0 truncate font-medium">{company.name}</span>
          <Button type="button" size="sm" variant="ghost" onClick={() => setCompany(null)}>
            Change
          </Button>
        </p>
      ) : (
        <CompanyPicker onPick={setCompany} scope={{ org: target.org }} />
      )}
    </RecordForm>
  );
}

export function PickCompanyDialog({
  organization,
  onPick,
  onClose,
}: {
  organization: RecordsQuery["organization"];
  onPick: (c: PickedCompany) => void;
  onClose: () => void;
}) {
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle>Show people at a company</DialogTitle>
        </DialogHeader>
        <CompanyPicker onPick={onPick} scope={{ below: true }} organization={organization} />
      </DialogContent>
    </Dialog>
  );
}
