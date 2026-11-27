# Downloadable data tools

Place the macro-enabled Excel workbooks in this directory:

- `Clinic data analysis tool v3.xlsm`
- `Validation tool v9b.xlsm`

The views in `apps/ui/views.py` look for these exact filenames here and stream them as
attachment downloads. If a file is not present, its download URL returns a clear
"not uploaded yet" 404 message.

Do not commit proprietary or large workbook files unless they are intended for
distribution with the project.
