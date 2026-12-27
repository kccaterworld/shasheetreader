/** A failed call, with the status the server answered (0: it could not be reached) and a
 * message for the user. */
export class ApiError extends Error {
  status: number;
  /** Set when a report about this failure carried the user's score (lib/reports.ts). */
  notice: string | null;

  constructor(status: number, message: string, notice: string | null = null) {
    super(message);
    this.status = status;
    this.notice = notice;
  }
}
