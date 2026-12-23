# Browser asset maintenance

Local edits to bundled JSONEditor replace the deprecated controllers probe with a Gecko engine check and remove the missing map directive. Bootstrap CSS also omits a reference to an unavailable map. Keep upstream license headers on refresh.

Font Awesome 4.6.3 WOFF2 was re-encoded with fontTools 4.61.1 after recalculating each nonempty glyf entry with recalcBounds. All 105 mismatches were corrected. The character map and all glyph coordinates were compared with the original. The CSS query suffix invalidates cached copies.

The installer compatibility job uses a disposable database and its generated admin login. Chrome and Firefox exercise the dashboard, migration panel, JSON editor and icon font. Static checks cover developer-tools diagnostics that browser console events may omit. Never run the installer CI workflow against live data.
