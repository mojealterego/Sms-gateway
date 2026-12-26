from app.jasmin_client import JasminClient

def test_dlr_status_normalization():
    assert JasminClient.canonical_status("DELIVERED")=="DELIVRD"
    assert JasminClient.canonical_status("ACCEPTD")=="ENROUTE"
    assert JasminClient.canonical_status("REJECTD")=="UNDELIV"
    assert JasminClient.canonical_status("unrecognised")=="UNKNOWN"
