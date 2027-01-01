"""Reports & Export for disk-backed datasets."""

from metricverity.disk_business_reports import render_business_reports


def disk_report_workspace(source, versions):
    render_business_reports(source, versions)
