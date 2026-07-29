from backend.schemas import (
    CameraAnchor,
    CameraInfo,
    Clothing,
    FrameMsg,
    Keypoint,
    PersonObject,
)


def test_frame_msg_roundtrip():
    msg = FrameMsg(
        ts=123.4,
        camera_id="cam_a",
        frame_seq=42,
        image_url="/api/snapshots/cam_a.jpg",
        persons=[
            PersonObject(
                track_id=1,
                person_id="p_xyz",
                name="Aiden",
                status="known",
                bbox=(0, 0, 100, 200),
                keypoints=[Keypoint(x=10, y=20, conf=0.9)],
                world_pos=(1.0, 1.5, 2.0),
                threat=42.0,
                clothing=Clothing(top_color="red", top_type="jacket", bottom_color="blue"),
                confidence=0.95,
                camera_id="cam_a",
            )
        ],
        camera=CameraInfo(
            camera_id="cam_a",
            anchor=CameraAnchor(pos=(0, 1, 0), zone="Front Door"),
            fov_deg=78,
        ),
    )
    j = msg.model_dump_json()
    assert '"type":"frame"' in j
    assert '"name":"Aiden"' in j
    parsed = FrameMsg.model_validate_json(j)
    assert parsed.persons[0].track_id == 1
    assert parsed.persons[0].clothing.top_color == "red"


def test_status_literal():
    p = PersonObject(track_id=1, bbox=(0, 0, 1, 1), camera_id="x")
    assert p.status == "unknown"
