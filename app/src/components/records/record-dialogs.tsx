"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import {
  createNote,
  createRecord,
  createTask,
  linkCompany,
  updateRecord,
  type CompanyRecord,
  type PersonRecord,
  type RecordFields,
  type RecordKind,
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
  onSaved,
  onClose,
}: {
  kind: RecordKind;
  onSaved: (id: string) => void;
  onClose: () => void;
}) {
  const fields = kind === "people" ? PERSON_FIELDS : COMPANY_FIELDS;
  const label = kind === "people" ? "Add person" : "Add company";
  return (
    <RecordForm
      title={label}
      submitLabel={label}
      fields={fields}
      initial={blank(fields)}
      save={(values) => createRecord(kind, toFields(values, false))}
      onSaved={onSaved}
      onClose={onClose}
    />
  );
}

export function EditRecordDialog({
  kind,
  record,
  onSaved,
  onClose,
}: {
  kind: RecordKind;
  record: PersonRecord | CompanyRecord;
  onSaved: () => void;
  onClose: () => void;
}) {
  const valuesOf = kind === "people" ? personValues : companyValues;
  return (
    <RecordForm
      title={kind === "people" ? "Edit person" : "Edit company"}
      submitLabel="Save"
      fields={kind === "people" ? PERSON_EDIT_FIELDS : COMPANY_EDIT_FIELDS}
      initial={valuesOf(record)}
      expected={record.updatedAt}
      valuesOf={valuesOf}
      save={(values, expected) => updateRecord(kind, record.id, toFields(values, true), expected)}
      onSaved={onSaved}
      onClose={onClose}
    />
  );
}

type Target = { type: "person" | "company"; id: string; name: string };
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
      save={(values) => createTask({ ...toFields(values, false), ...link(target) })}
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
      save={(values) => createNote({ ...toFields(values, false), ...link(target) })}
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
      save={(values) => linkCompany(target.id, company!.id, String(values.role).trim())}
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
        <CompanyPicker onPick={setCompany} />
      )}
    </RecordForm>
  );
}

export function PickCompanyDialog({ onPick, onClose }: { onPick: (c: PickedCompany) => void; onClose: () => void }) {
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle>Show people at a company</DialogTitle>
        </DialogHeader>
        <CompanyPicker onPick={onPick} />
      </DialogContent>
    </Dialog>
  );
}
