# Reports

Open **Reports**, choose what to include and the period, and choose **Generate report**. Everybody who can sign in can make one. The audit log is only for administrators.

| Part | What is in it |
|---|---|
| Overview | How many machines have a recent backup, backups made and failed, the success rate, and what needs attention now |
| Virtual machines | For each machine: its state, newest backup, restore points, backups made and failed in the period, its job, or why it has none |
| Backups | Every backup in the period: when, how long it took, how much was read and stored |
| What went wrong | Failed runs and warnings of every kind, with the reason |
| Restores and checks | Who restored what, boot tests and verification |
| Storage | Free space, when it will be full at this pace, and the offsite copies |
| Audit log | Who did what in the console, and whether the log is unchanged |

The state of machines and storage is always the state now. Everything else is about the period you chose. Times are by the server's clock.

## Taking it along

- **Print or save as PDF** opens the print window of your browser. Choose **Save as PDF** there for a file.
- **Excel** has a sheet for each part, with real dates and numbers, so you can sort and filter.
- **CSV** is for other programs. Sizes are in bytes and durations in seconds.
- **Web page** is one file that opens in any browser, without this server.

The page shows at most 2,000 lines of a table, and so does the PDF. The files have up to 50,000. Downloads are written to the audit log.

## How far back it goes

A report can only show runs that the server still remembers, which is about half a year. For longer records, download one every month: choose **The month before this one**.

To get a short summary by email every day or every Monday, see [Alerts](alerts.md).
