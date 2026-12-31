/**
 * How a Records request says which organization (tenant) its record is in.
 *
 * The value is a tenant id, percent-encoded. The dashboard's server reads it and
 * asks the bridge for a token acting there (`acting-headers.ts`); the bridge
 * itself never sees the header and trusts only the token.
 */
export const ORGANIZATION_HEADER = "x-genus-organization";
