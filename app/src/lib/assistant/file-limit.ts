/** Bytes one file for the Assistant may be: 25 MB. The server refuses a larger one (`robothor/assistant/files.py`). */
export const MAX_FILE_BYTES = 25 * 1024 * 1024;

/** The same with the form around it. */
export const MAX_FILE_BODY_BYTES = MAX_FILE_BYTES + 1024 * 1024;

export const FILE_TOO_LARGE = `It is larger than ${MAX_FILE_BYTES / (1024 * 1024)} MB.`;
